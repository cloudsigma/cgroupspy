"""Opt-in real active-QEMU and same-host migration qualification (Python 3 only)."""
import json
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
    result = subprocess.run(argv, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=timeout, text=True)
    return result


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
            if b'QMP' not in f.readline():
                raise QualificationError('invalid QMP greeting')
            f.write(b'{"execute":"qmp_capabilities"}\r\n')
            if not f.readline():
                raise QualificationError('QMP capability negotiation failed')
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


def validate_shared_windows(windows, names):
    if len(windows) != 3:
        raise QualificationError('expected exactly three shared windows')
    for index, window in enumerate(windows, 1):
        if len(window) != len(names):
            raise QualificationError('shared window {0} guest count mismatch'.format(index))
        for name, delta in zip(names, window):
            if (delta.get('generation_stable') is not True or
                    delta.get('interval_seconds') is None or delta['interval_seconds'] <= 0 or
                    delta.get('cpu_cores') is None or delta['cpu_cores'] <= .01):
                raise QualificationError('shared window {0} invalid/idle for {1}'.format(index, name))


def validate_migration_deltas(src_before, src_after, dst_before, dst_after):
    src_delta, dst_delta = src_after.delta(src_before), dst_after.delta(dst_before)
    if src_delta.get('generation_stable') is not True or dst_delta.get('generation_stable') is not True:
        raise QualificationError('migration CPU snapshots were invalidated')
    if src_delta.get('cpu_cores') is None or src_delta['cpu_cores'] > .02:
        raise QualificationError('source continued accruing CPU after migration')
    if dst_delta.get('cpu_cores') is None or dst_delta['cpu_cores'] <= .02:
        raise QualificationError('destination did not continue consuming CPU')
    # A source-to-destination comparison is intentionally not a time delta: the
    # cgroup generation changed during migration and must not be treated as stable.
    source_identity, destination_identity = src_before.to_dict(), dst_after.to_dict()
    if (source_identity.get('generation') == destination_identity.get('generation') and
            source_identity.get('version') == destination_identity.get('version') and
            source_identity.get('uuid') == destination_identity.get('uuid')):
        raise QualificationError('migration did not expose distinct source/destination identity')
    mixed = dst_after.delta(src_before)
    if mixed.get('generation_stable') is not False or mixed.get('cpu_cores') is not None:
        raise QualificationError('cross-generation migration delta was not invalidated')
    return src_delta, dst_delta


def launch_guest(qemu, systemd_run, setpriv, taskset, cpu, uid, gid, unit, name,
                 image, scratch, label, incoming=None):
    qmp_path, pid_path, stderr_path = (scratch / (label + suffix) for suffix in
                                      ('.qmp', '.pid', '.stderr'))
    debug_path = scratch / (label + '.debug')
    argv = [qemu, '-name', name, '-machine', 'pc', '-accel', 'tcg,thread=single',
            '-m', '96M', '-smp', '1', '-drive',
            'file={0},format=raw,if=floppy,readonly=on'.format(image), '-boot', 'order=a',
            '-nic', 'none', '-display', 'none', '-serial', 'none', '-monitor', 'none',
            '-no-reboot', '-debugcon', 'file:{0}'.format(debug_path), '-global',
            'isa-debugcon.iobase=0xe9', '-qmp', 'unix:{0},server=on,wait=off'.format(qmp_path),
            '-pidfile', str(pid_path)]
    if incoming:
        argv += ['-incoming', 'unix:{0}'.format(incoming)]
    command = ['sudo', systemd_run, '--scope', '--slice=machine.slice', '--unit=' + unit,
               '--quiet', '--', setpriv, '--reuid=' + str(uid), '--regid=' + str(gid),
               '--init-groups', taskset, '-c', str(cpu)] + argv
    stderr = open(stderr_path, 'w')
    try:
        launcher = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=stderr, text=True)
    finally:
        stderr.close()
    return {'unit': unit, 'name': name, 'qmp': qmp_path, 'pid': pid_path,
            'debug': debug_path, 'stderr': stderr_path, 'launcher': launcher}


def verified_owner(guest, pid):
    unit = guest['unit']
    if not owned_unit(unit, pid):
        return False
    group = scope_state(unit)
    expected = '/machine.slice/' + unit
    if group != expected or not guest['pid'].is_file():
        return False
    try:
        qpid = int(guest['pid'].read_text().strip())
        cgroup = pathlib.Path('/proc/{0}/cgroup'.format(qpid)).read_text()
        owned = (any(line.endswith(':' + expected) for line in cgroup.splitlines()) and
                 qmp(guest['qmp'], 'query-name').get('name') == guest['name'])
        if owned:
            # Keep the identity proven before QEMU can remove its pidfile.
            guest['owned_pid'] = qpid
            guest['ownership_proven'] = True
        return owned
    except (OSError, ValueError, QualificationError, json.JSONDecodeError):
        return False


def cleanup_guest(guest, pid, systemctl):
    # A migrated source may exit naturally before finally{} cleanup. Accept only
    # the exact PID recorded after our earlier live cgroup/QMP proof.
    if (guest.get('ownership_proven') and guest.get('owned_pid') and
            not pathlib.Path('/proc/{0}'.format(guest['owned_pid'])).exists()):
        return
    if not verified_owner(guest, pid):
        raise QualificationError('refusing cleanup without live PID, cgroup and QMP identity proof: ' + guest['name'])
    if not isinstance(guest.get('owned_pid'), int):
        try:
            guest['owned_pid'] = int(guest['pid'].read_text().strip())
        except (OSError, ValueError, AttributeError):
            raise QualificationError('verified guest has no readable PID: ' + guest['name'])
    try:
        qmp(guest['qmp'], 'quit')
    except (OSError, QualificationError):
        # The guest may have exited after QMP quit; ownership was proven immediately above.
        pass
    owned_pid = guest.get('owned_pid')
    if not isinstance(owned_pid, int) or owned_pid <= 0:
        raise QualificationError('verified guest has no retained PID: ' + guest['name'])
    try:
        wait_for(lambda: not pathlib.Path('/proc/{0}'.format(owned_pid)).exists(),
                 'owned QEMU PID disappearance', 5)
    except (OSError, QualificationError):
        # Only the exact scope proven above may be stopped; never kill sudo/launcher processes.
        try:
            run_checked(['sudo', systemctl, 'stop', guest['unit']], timeout=8)
        except subprocess.CalledProcessError as exc:
            # systemd may reap an already-exited transient scope between the
            # ownership proof and this fallback. Treat that race as complete
            # only after the exact recorded QEMU PID is absent.
            if exc.returncode != 5 or pathlib.Path('/proc/{0}'.format(owned_pid)).exists():
                raise
            return
        wait_for(lambda: not pathlib.Path('/proc/{0}'.format(owned_pid)).exists(),
                 'owned QEMU PID disappearance after scope stop', 5)


def main():
    require_gate()
    from cgroupspy.vm import VMTree
    from cgroupspy.diagnostics import analyse_contention
    from cgroupspy.metrics import capabilities as metric_capabilities
    qemu = shutil.which('qemu-system-x86_64')
    systemd_run, systemctl, taskset, setpriv = (shutil.which(x) for x in
                                                 ('systemd-run', 'systemctl', 'taskset', 'setpriv'))
    if not qemu or not systemd_run or not systemctl or not taskset or not setpriv:
        raise QualificationError('runner QEMU/systemd/taskset/setpriv tools missing')
    cpus = sorted(os.sched_getaffinity(0))
    if not cpus:
        raise QualificationError('runner exposes no CPU for guest placement')
    cpu, uid, gid = cpus[0], os.getuid(), os.getgid()
    run_checked([qemu, '-accel', 'help'])
    # Linux's sockaddr_un sun_path is 108 bytes including NUL; keep every socket path shorter.
    scratch = pathlib.Path(tempfile.mkdtemp(prefix='cgq-', dir='/tmp'))
    if len(str(scratch / 'migration.sock').encode()) >= 108:
        raise QualificationError('private socket path exceeds sockaddr_un limit')
    guests = []
    launchers = []
    try:
        image = scratch / 'spin.img'
        sector = bytearray(1440 * 1024)
        sector[:9] = b'\xb0\x58\xba\xe9\x00\xee\xeb\xfe\x90'  # OUT 'X' to debug port, then spin.
        sector[510:512] = b'\x55\xaa'
        image.write_bytes(sector)
        names = ['cgq' + uuid.uuid4().hex[:10] for _ in range(2)]
        for label, name in zip(('a', 'b'), names):
            unit = 'machine-qemu-{0}-{1}.scope'.format(os.getpid(), name)
            guest = launch_guest(qemu, systemd_run, setpriv, taskset, cpu, uid, gid,
                                 unit, name, image, scratch, label)
            guests.append(guest)
            launchers.append(guest['launcher'])
            wait_for(lambda g=guest: g['qmp'].exists() and g['pid'].exists(), 'owned guest startup')
            if not verified_owner(guest, os.getpid()):
                raise QualificationError('guest startup ownership proof failed: ' + name)
            if not isinstance(guest.get('owned_pid'), int):
                raise QualificationError('ownership proof did not retain the guest PID: ' + name)
            wait_for(lambda g=guest: g['debug'].exists() and b'X' in g['debug'].read_bytes(),
                     'BIOS execution marker for ' + name)
        def samples():
            with VMTree.discover(root_path='/sys/fs/cgroup/machine.slice', version=2) as inv:
                vms = [inv.get_vm_node(n) for n in names]
                if not all(vms):
                    return None
                return [(vm.name, vm.raw_path, vm.snapshot()) for vm in vms]
        windows = []
        for _ in range(3):
            before = samples()
            time.sleep(.65)
            after = samples()
            if not before or not after or [x[1] for x in before] != [x[1] for x in after]:
                raise QualificationError('shared active sample identity changed')
            delta = [b[2].delta(a[2]) for a, b in zip(before, after)]
            windows.append(delta)
        validate_shared_windows(windows, names)
        with VMTree.discover(root_path='/sys/fs/cgroup/machine.slice', version=2) as inv:
            evidence = analyse_contention([inv.get_vm_node(n) for n in names])
            sustained_vms = [inv.get_vm_node(n) for n in names]
            expected_identity = {vm.raw_path: vm.name for vm in sustained_vms}
            sustained = analyse_contention(sustained_vms, interval=.2, samples=4)
            sustained_rows = sustained.get('sustained', [])
            sustained_by_identity = {row.get('guest'): row for row in sustained_rows}
            if set(sustained_by_identity) != set(expected_identity):
                raise QualificationError('shared sustained report missing original guests')
            for identity, name in expected_identity.items():
                row = sustained_by_identity[identity]
                cpu_windows = row.get('cpu_cores', [])
                if (row.get('requested_windows') != 3 or row.get('valid_windows') != 3 or
                        len(cpu_windows) != 3 or any(value is None for value in cpu_windows)):
                    raise QualificationError('shared sustained report lacks three readable valid windows: ' + name)
        reports = evidence.get('reports', [])
        overlaps = [f for f in evidence.get('findings', []) if f.get('code') == 'shared_window_cpu_overlap']
        if (len(reports) != 2 or not all(r.get('delta', {}).get('cpu_cores', 0) > 0 for r in reports) or
                not overlaps or set(overlaps[0].get('guests', [])) != set(names)):
            raise QualificationError('contention evidence missing for concurrent guests')
        source = guests[0]
        migration = scratch / 'migration.sock'
        target_name = source['name'] + 'dst'
        target_unit = 'machine-qemu-{0}-{1}.scope'.format(os.getpid(), target_name)
        target = launch_guest(qemu, systemd_run, setpriv, taskset, cpu, uid, gid,
                              target_unit, target_name, image, scratch, 'dst', migration)
        guests.append(target)
        launchers.append(target['launcher'])
        wait_for(lambda: target['qmp'].exists() and target['pid'].exists(), 'destination startup')
        if not verified_owner(target, os.getpid()):
            raise QualificationError('destination startup ownership proof failed')
        if not isinstance(target.get('owned_pid'), int):
            raise QualificationError('ownership proof did not retain the destination PID')
        wait_for(lambda: migration.exists(), 'private migration receiver socket')
        qmp(source['qmp'], 'migrate', {'uri': 'unix:' + str(migration)})
        wait_for(lambda: qmp(source['qmp'], 'query-migrate').get('status') in ('completed', 'failed'),
                 'migration completion', 20)
        if qmp(source['qmp'], 'query-migrate').get('status') != 'completed':
            raise QualificationError('QEMU migration did not complete')
        if qmp(source['qmp'], 'query-status').get('status') != 'postmigrate':
            raise QualificationError('source QEMU did not enter postmigrate')
        if qmp(target['qmp'], 'query-status').get('status') != 'running':
            raise QualificationError('destination QEMU is not running after migration')
        with VMTree.discover(root_path='/sys/fs/cgroup/machine.slice', version=2) as inv:
            src, dest = inv.get_vm_node(source['name']), inv.get_vm_node(target_name)
            if src is None or dest is None or dest.name != target_name:
                raise QualificationError('source/destination identity missing after migration')
            src_before, dst_before = src.snapshot(), dest.snapshot()
            time.sleep(.8)
            src_after, dst_after = src.snapshot(), dest.snapshot()
            # Cross-generation deltas must not supply a CPU rate.
            _, dst_delta = validate_migration_deltas(src_before, src_after, dst_before, dst_after)
            capabilities = metric_capabilities(dest)
    finally:
        errors = []
        for guest in reversed(guests):
            try:
                cleanup_guest(guest, os.getpid(), systemctl)
            except Exception as exc:
                errors.append('cleanup {0}: {1}'.format(guest['name'], exc))
            try:
                guest['launcher'].wait(timeout=4)
                if guest['launcher'].returncode not in (0, -15, -9):
                    errors.append('launcher {0} exited {1}: {}'.format(
                        guest['name'], guest['launcher'].returncode,
                        guest['stderr'].read_text() if guest['stderr'].exists() else ''))
            except subprocess.TimeoutExpired:
                errors.append('launcher {0} still running; stderr: {}'.format(
                    guest['name'], guest['stderr'].read_text() if guest['stderr'].exists() else ''))
        if errors:
            message = '; '.join(errors) + '; retained owned scratch ' + str(scratch)
            if sys.exc_info()[0] is None:
                raise QualificationError(message)
            print('cleanup errors during qualification failure: ' + message, file=sys.stderr)
        else:
            shutil.rmtree(str(scratch))

    print('shared_windows=3 contention_guests={0}; contention=shared_window_cpu_overlap; migration=completed; '
          'destination_status=running; cross_generation=invalidated; sustained_windows=3_per_guest; '
          'destination_cpu={2:.3f}; metrics_capabilities={1}; cleanup=verified'.format(
              len(names), json.dumps(capabilities, sort_keys=True), dst_delta['cpu_cores']))


if __name__ == '__main__':
    main()
