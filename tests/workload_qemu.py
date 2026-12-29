"""Opt-in real active-QEMU and same-host migration qualification (Python 3 only).

The runner is deliberately separate from the Python 2.7 package test suite. It
starts only disposable TCG guests under uniquely named transient systemd scopes.
"""
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid

from tests.guest_lifecycle import QualificationError

REPO = 'cloudsigma/cgroupspy'


def require_gate():
    if (os.environ.get('CGROUPSPY_RUN_WORKLOAD_QUALIFICATION') != '1' or
            os.environ.get('CI') != 'true' or os.environ.get('GITHUB_ACTIONS') != 'true' or
            os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted' or
            os.environ.get('RUNNER_OS') != 'Linux' or
            os.environ.get('GITHUB_REPOSITORY') != REPO or
            os.environ.get('GITHUB_EVENT_NAME') != 'pull_request' or
            os.environ.get('GITHUB_JOB') != 'workload' or
            not os.environ.get('RUNNER_TEMP') or os.geteuid() == 0):
        raise QualificationError('workload gate context/opt-in is not exact; refusing host access')


def run_checked(argv, timeout=8):
    return subprocess.run(argv, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout, text=True)


def owned_unit(unit, pid):
    return bool(re.match(r'^machine-qemu-{0}-cgq[0-9a-f]+(?:dst)?\.scope$'.format(pid), unit))


def scope_state(unit):
    return run_checked(['systemctl', 'show', '--property=ControlGroup', '--value', unit]).stdout.strip()


def qmp(path, command, args=None):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(3)
        s.connect(str(path))
        f = s.makefile('rwb', buffering=0)
        try:
            greeting = f.readline()
            if b'QMP' not in greeting:
                raise QualificationError('invalid QMP greeting')
            f.write(b'{"execute":"qmp_capabilities"}\r\n')
            if not f.readline():
                raise QualificationError('QMP capability negotiation failed')
            import json
            request = {'execute': command}
            if args:
                request['arguments'] = args
            f.write((json.dumps(request) + '\r\n').encode())
            while True:
                reply = json.loads(f.readline())
                if 'return' in reply:
                    return reply['return']
                if 'error' in reply:
                    raise QualificationError('QMP command failed: ' + command)
        finally:
            f.close()


def wait_for(predicate, label, seconds=12):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(.2)
    raise QualificationError('timeout waiting for ' + label)


def main():
    require_gate()
    from cgroupspy.vm import VMTree
    qemu = shutil.which('qemu-system-x86_64')
    systemd_run, systemctl, taskset, setpriv = (shutil.which(x) for x in
                                                 ('systemd-run', 'systemctl', 'taskset', 'setpriv'))
    if not qemu or not systemd_run or not systemctl or not taskset or not setpriv:
        raise QualificationError('runner QEMU/systemd/taskset/setpriv tools missing')
    cpus = sorted(os.sched_getaffinity(0))
    if not cpus:
        raise QualificationError('runner exposes no CPU for guest placement')
    cpu = cpus[0]
    uid, gid = os.getuid(), os.getgid()
    run_checked([qemu, '-accel', 'help'])
    scratch = pathlib.Path(tempfile.mkdtemp(prefix='cgroupspy-workload-', dir=os.environ['RUNNER_TEMP']))
    owned = []
    launchers = []
    try:
        # BIOS boot sector: valid signature and a tight, unmistakable CPU-active loop.
        image = scratch / 'spin.img'
        sector = bytearray(512)
        sector[:3] = b'\xeb\xfe\x90'
        sector[510:512] = b'\x55\xaa'
        image.write_bytes(sector)
        guests = []
        for label in ('a', 'b'):
            name = 'cgq' + uuid.uuid4().hex[:10]
            unit = 'machine-qemu-{0}-{1}.scope'.format(os.getpid(), name)
            qmp_path = scratch / (label + '.qmp')
            pid_path = scratch / (label + '.pid')
            argv = [qemu, '-name', name, '-machine', 'pc', '-accel', 'tcg,thread=single',
                    '-m', '96M', '-smp', '1', '-drive', 'file={0},format=raw,if=floppy,readonly=on'.format(image),
                    '-nic', 'none', '-display', 'none', '-serial', 'none', '-monitor', 'none', '-no-reboot',
                    '-qmp', 'unix:{0},server=on,wait=off'.format(qmp_path), '-pidfile', str(pid_path)]
            # systemd-run owns the exact process group; no shell and no host listener.
            command = ['sudo', systemd_run, '--scope', '--slice=machine.slice', '--unit=' + unit,
                       '--quiet', '--', setpriv, '--reuid=' + str(uid), '--regid=' + str(gid),
                       '--init-groups', taskset, '-c', str(cpu)] + argv
            launcher = subprocess.Popen(command,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            launchers.append(launcher)
            owned.append((unit, name, qmp_path, pid_path))
            wait_for(lambda: qmp_path.exists(), 'private QMP socket')
            guests.append(name)
        # Read-only inventory and repeated evidence that both BIOS loops are consuming CPU.
        def find():
            with VMTree.discover(root_path='/sys/fs/cgroup/machine.slice', version=2) as inv:
                found = [inv.get_vm_node(n) for n in guests]
                if all(found):
                    return [(vm.name, vm.raw_path, vm.snapshot()) for vm in found]
            return None
        first = None
        for _ in range(10):
            first = find()
            if first:
                break
            time.sleep(.25)
        if not first:
            raise QualificationError('VMTree did not resolve both uniquely named live guests')
        time.sleep(1.0)
        second = find()
        if not second or [x[1] for x in first] != [x[1] for x in second]:
            raise QualificationError('guest cgroup identity changed before migration')
        deltas = [b[2].delta(a[2]) for a, b in zip(first, second)]
        if not all(d.get('cpu_cores') is not None and d['cpu_cores'] > .02 for d in deltas):
            raise QualificationError('repeated samples did not prove CPU-active execution')
        from cgroupspy.diagnostics import analyse_contention
        with VMTree.discover(root_path='/sys/fs/cgroup/machine.slice', version=2) as inv:
            vms = [inv.get_vm_node(n) for n in guests]
            if not all(vms):
                raise QualificationError('active guests disappeared before contention sample')
            evidence = analyse_contention(vms)
            reports = evidence.get('reports', [])
            if len(reports) != 2 or not all(r.get('delta', {}).get('cpu_cores', 0) > 0 for r in reports):
                raise QualificationError('shared-window contention evidence missing for both guests')
            finding = [f for f in evidence.get('findings', []) if f.get('code') == 'shared_window_cpu_overlap']
            if not finding or set(finding[0].get('guests', [])) != set(guests):
                raise QualificationError('contention overlap did not identify both active guests')

        unit, name, qpath, _ = owned[0]
        before = scope_state(unit)
        if not before.startswith('/machine.slice/'):
            raise QualificationError('owned QEMU scope escaped machine.slice')
        # QMP migration uses a private UNIX socket, waits for completion and verifies source exit.
        migration = scratch / 'migration.sock'
        # Start a matching destination with a private incoming UNIX socket; no TCP listener.
        target_name = name + 'dst'
        target_unit = 'machine-qemu-{0}-{1}.scope'.format(os.getpid(), target_name)
        target_qmp = scratch / 'dst.qmp'
        target_pid = scratch / 'dst.pid'
        dst_argv = [qemu, '-name', target_name, '-machine', 'pc', '-accel', 'tcg,thread=single',
                    '-m', '96M', '-smp', '1', '-drive', 'file={0},format=raw,if=floppy,readonly=on'.format(image),
                    '-nic', 'none', '-incoming', 'unix:{0}'.format(migration), '-display', 'none',
                    '-serial', 'none', '-monitor', 'none', '-qmp', 'unix:{0},server=on,wait=off'.format(target_qmp),
                    '-pidfile', str(target_pid)]
        command = ['sudo', systemd_run, '--scope', '--slice=machine.slice', '--unit=' + target_unit,
                   '--quiet', '--', setpriv, '--reuid=' + str(uid), '--regid=' + str(gid),
                   '--init-groups', taskset, '-c', str(cpu)] + dst_argv
        launcher = subprocess.Popen(command,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        launchers.append(launcher)
        owned.append((target_unit, target_name, target_qmp, target_pid))
        wait_for(lambda: target_qmp.exists(), 'destination QMP socket')
        wait_for(lambda: migration.exists(), 'private migration receiver socket')
        qmp(qpath, 'migrate', {'uri': 'unix:' + str(migration)})
        wait_for(lambda: qmp(qpath, 'query-migrate').get('status') in ('completed', 'failed'), 'migration completion', 20)
        if qmp(qpath, 'query-migrate').get('status') != 'completed':
            raise QualificationError('QEMU migration did not complete')
        # Verify source entered postmigrate and stopped accruing CPU while destination accrues it.
        status = qmp(qpath, 'query-status').get('status')
        if status != 'postmigrate':
            raise QualificationError('source QEMU did not enter postmigrate state: ' + str(status))
        with VMTree.discover(root_path='/sys/fs/cgroup/machine.slice', version=2) as inv:
            src = inv.get_vm_node(name)
            dest = inv.get_vm_node(target_name)
            if src is None or dest is None or dest.name != target_name:
                raise QualificationError('source/destination identity missing from VMTree after migration')
            src_before, dst_before = src.snapshot(), dest.snapshot()
            time.sleep(.8)
            src_after, dst_after = src.snapshot(), dest.snapshot()
            src_delta, dst_delta = src_after.delta(src_before), dst_after.delta(dst_before)
            if src_delta.get('cpu_cores') is None or src_delta['cpu_cores'] > .02:
                raise QualificationError('source continued accruing CPU after migration')
            if dst_delta.get('cpu_cores') is None or dst_delta['cpu_cores'] <= .02:
                raise QualificationError('destination did not continue consuming CPU after migration')
        print('active_cpu_cores={0}; contention_guests={1}; migration=completed'.format(
            [d['cpu_cores'] for d in deltas], len(reports)))
    finally:
        # Only stop units created above; each unit name includes this process PID and random guest name.
        errors = []
        for unit, name, _, pid in reversed(owned):
            if not owned_unit(unit, os.getpid()):
                errors.append('refused unrecognized owned unit')
                continue
            try:
                state = scope_state(unit)
                if not state.startswith('/machine.slice/'):
                    raise QualificationError('owned scope location missing or outside machine.slice')
                    run_checked(['sudo', systemctl, 'stop', unit], timeout=8)
                if pid.exists():
                    pid.unlink()
            except Exception as exc:
                errors.append('cleanup {0}: {1}'.format(name, exc))
        for launcher in launchers:
            try:
                launcher.wait(timeout=4)
                if launcher.returncode not in (0, -15, -9):
                    errors.append('scope launcher exited with status {0}'.format(launcher.returncode))
            except subprocess.TimeoutExpired:
                launcher.kill()
                launcher.wait(timeout=2)
                errors.append('scope launcher did not exit after owned scope stop')
        if not errors:
            shutil.rmtree(str(scratch))
        else:
            raise QualificationError('; '.join(errors) + '; retained owned scratch ' + str(scratch))


if __name__ == '__main__':
    main()
