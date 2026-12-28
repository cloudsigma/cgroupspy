"""Opt-in, disposable libvirt/QEMU guest qualification; never run as root."""
from __future__ import print_function

import os
import sys
import time
import uuid


class QualificationError(RuntimeError):
    pass


def _require_environment():
    if os.environ.get('CGROUPSPY_RUN_GUEST_QUALIFICATION') != '1':
        raise QualificationError('explicit opt-in missing; refusing libvirt access')
    if os.environ.get('CI') != 'true' or os.environ.get('GITHUB_ACTIONS') != 'true':
        raise QualificationError('must run only in the dedicated GitHub Actions job')
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        raise QualificationError('repository test must not run as root')
    if (not os.environ.get('RUNNER_TEMP') or
            os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'):
        raise QualificationError('not a GitHub-hosted runner')
    if (os.environ.get('GITHUB_REPOSITORY') != 'cloudsigma/cgroupspy' or
            os.environ.get('GITHUB_JOB') != 'guest' or
            os.environ.get('GITHUB_EVENT_NAME') != 'pull_request' or
            os.environ.get('RUNNER_OS') != 'Linux'):
        raise QualificationError('unexpected repository, runner or workflow context')


def _is_no_domain(exc, libvirt):
    code = getattr(exc, 'get_error_code', lambda: None)()
    return code == getattr(libvirt, 'VIR_ERR_NO_DOMAIN', object())


def _lookup(conn, libvirt, ident):
    try:
        return conn.lookupByUUIDString(ident)
    except libvirt.libvirtError as exc:
        if _is_no_domain(exc, libvirt):
            return None
        raise


def _wait(predicate, description, timeout=20):
    monotonic = getattr(time, 'monotonic', time.time)
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.25)
    raise QualificationError('timed out waiting for ' + description)


def _cleanup(conn, libvirt, ident, name):
    """Destroy only the verified transient; confirm UUID disappearance safely."""
    found = _lookup(conn, libvirt, ident)
    if found is None:
        return
    if found.UUIDString().lower() != ident.lower() or found.name() != name:
        raise QualificationError('refusing cleanup: domain ownership mismatch')
    if found.isPersistent():
        raise QualificationError('refusing cleanup: domain is persistent')
    found.destroy()
    # Do not call methods on `found` after destroy; only query by the expected UUID.
    _wait(lambda: _lookup(conn, libvirt, ident) is None,
          'exact transient UUID disappearance')


def _domain_xml(name, ident):
    return ("<domain type='qemu'><name>{0}</name><uuid>{1}</uuid>"
            "<memory unit='MiB'>128</memory><currentMemory unit='MiB'>128</currentMemory>"
            "<vcpu placement='static'>2</vcpu><os><type arch='x86_64' machine='pc'>hvm</type>"
            "</os><cpu mode='custom' match='minimum'><model fallback='allow'>qemu64</model>"
            "</cpu><devices><emulator>/usr/bin/qemu-system-x86_64</emulator></devices>"
            "</domain>").format(name, ident)


def run():
    _require_environment()
    import libvirt
    from cgroupspy.vm import VMTree

    conn = libvirt.openReadOnly('qemu:///system')
    if conn is None:
        raise QualificationError('cannot open read-only system libvirt connection')
    name = 'cgq' + uuid.uuid4().hex[:12]
    ident = str(uuid.uuid4())
    created = False
    writer = None
    try:
        uri = conn.getURI()
        if uri not in ('qemu:///system', 'qemu+unix:///system?socket=/var/run/libvirt/libvirt-sock'):
            raise QualificationError('unexpected libvirt URI: ' + str(uri))
        if conn.listAllDomains():
            raise QualificationError('refusing qualification while any existing guest domain is present')
        if _lookup(conn, libvirt, ident) is not None:
            raise QualificationError('random UUID unexpectedly exists')
        # A write-capable connection is used only for this explicitly created transient.
        writer = libvirt.open('qemu:///system')
        if writer is None:
            raise QualificationError('cannot open local system libvirt connection')
        try:
            domain = writer.createXML(_domain_xml(name, ident), libvirt.VIR_DOMAIN_START_PAUSED)
            created = True
            if domain.UUIDString().lower() != ident or domain.name() != name:
                raise QualificationError('created domain identity does not match request')
            _wait(lambda: _lookup(conn, libvirt, ident) is not None,
                  'domain registration')

            # Search only the machine.slice subtree; require the production read-only resolver.
            machine_root = '/sys/fs/cgroup/machine.slice'
            with VMTree.discover(root_path=machine_root, version=2,
                                 libvirt_lookup=True) as inventory:
                vm = inventory.get_vm_node(ident)
                if vm is None or vm.uuid != ident or vm.name != name:
                    raise QualificationError('real VMTree resolver did not identify the guest')
                if set(vm.vcpus_by_id) != {0, 1}:
                    raise QualificationError('expected two indexed vCPU groups, got {0}'.format(
                        len(vm.vcpus_by_id)))
                first = vm.snapshot()
                time.sleep(0.5)
                second = vm.snapshot()
                delta = second.delta(first)
                if not isinstance(delta, dict) or delta.get('interval_seconds', 0) <= 0:
                    raise QualificationError('snapshot delta missing a positive interval')
                if delta.get('generation_stable') is not True:
                    raise QualificationError('snapshot generation changed between samples')
                cpu = second.to_dict().get('cpu', {})
                if cpu.get('usage_unit') != 'usec' or cpu.get('usage_native') is None:
                    raise QualificationError('expected native CPU accounting in microseconds')
                if delta.get('cpu_cores') is None:
                    raise QualificationError('CPU usage delta is unavailable')
                if second.to_dict().get('generation') is None:
                    raise QualificationError('snapshot does not expose generation identity')
                if inventory.get_vm_node(name) is not vm:
                    raise QualificationError('name lookup did not identify the same guest')
                print('guest={0} uuid={1} path={2} vcpus={3}'.format(
                    vm.name, vm.uuid, vm.raw_path, len(vm.vcpus_by_id)))
                print('delta interval_seconds={0}'.format(delta['interval_seconds']))
                _cleanup(writer, libvirt, ident, name)
                created = False
                inventory.refresh()
                if not vm.is_stale():
                    raise QualificationError('old VM record was not marked stale on refresh')
                def guest_gone():
                    inventory.refresh()
                    return (inventory.get_vm_node(ident) is None and
                            inventory.get_vm_node(name) is None)
                _wait(guest_gone, 'guest cgroup disappearance from refreshed inventory')
        finally:
            try:
                if created:
                    _cleanup(writer, libvirt, ident, name)
                    created = False
            finally:
                writer.close()
    finally:
        conn.close()


if __name__ == '__main__':
    try:
        run()
    except Exception as exc:
        print('guest qualification FAILED: {0}'.format(exc), file=sys.stderr)
        raise
