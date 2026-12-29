"""Hosted-only manager API qualification on newly-created transient objects."""
from __future__ import print_function

import os
import subprocess
import sys
import uuid

from tests.guest_lifecycle import QualificationError, _cleanup, _lookup, _wait


def _require_environment():
    if (os.environ.get('CGROUPSPY_RUN_GUEST_QUALIFICATION') != '1' or
            os.environ.get('CI') != 'true' or os.environ.get('GITHUB_ACTIONS') != 'true' or
            os.environ.get('GITHUB_REPOSITORY') != 'cloudsigma/cgroupspy' or
            os.environ.get('GITHUB_JOB') != 'manager-qualification' or
            os.environ.get('GITHUB_EVENT_NAME') != 'pull_request' or
            os.environ.get('RUNNER_OS') != 'Linux' or
            os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted' or
            not os.environ.get('RUNNER_TEMP')):
        raise QualificationError('manager qualification requires its dedicated hosted PR job')
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        raise QualificationError('repository manager test must not run as root')


def _domain_xml(name, ident):
    return ("<domain type='qemu'><name>{0}</name><uuid>{1}</uuid>"
            "<memory unit='MiB'>128</memory><currentMemory unit='MiB'>128</currentMemory>"
            "<vcpu>2</vcpu><os><type arch='x86_64' machine='pc'>hvm</type></os>"
            "<cpu mode='custom' match='minimum'><model fallback='allow'>qemu64</model></cpu>"
            "<devices><emulator>/usr/bin/qemu-system-x86_64</emulator></devices></domain>").format(name, ident)


def _systemd_check():
    """Use only the current user's manager; never bootstrap or sudo a system service."""
    name = None
    invocation = None
    manager = None
    try:
        import dbus
        bus = dbus.SessionBus()
        root = bus.get_object('org.freedesktop.systemd1', '/org/freedesktop/systemd1')
        manager = dbus.Interface(root, 'org.freedesktop.systemd1.Manager')
        name = 'cgq-' + uuid.uuid4().hex + '.service'
        command = ['/usr/bin/systemd-run', '--user', '--quiet', '--collect',
                   '--unit=' + name, '--property=RuntimeMaxSec=90s',
                   '/usr/bin/sleep', '80']
        subprocess.check_call(command, timeout=15)
        path = manager.GetUnit(name)
        props = lambda unit_path: dbus.Interface(
            bus.get_object('org.freedesktop.systemd1', unit_path),
            'org.freedesktop.DBus.Properties')
        proxy = props(path)
        unit = proxy.GetAll('org.freedesktop.systemd1.Unit')
        ident = unit.get('InvocationID')
        if str(unit.get('Id')) != name or str(unit.get('ActiveState')) != 'active':
            raise QualificationError('created user service identity/state mismatch')
        invocation = ''.join('%02x' % int(n) for n in ident)
        if len(invocation) != 32 or not any(c != '0' for c in invocation):
            raise QualificationError('created user service has invalid invocation ID')
        from cgroupspy.managers import SystemdManager
        from cgroupspy.policies import ResourcePolicy
        adapter = SystemdManager(manager, props, name, invocation)
        plan = adapter.plan(ResourcePolicy(cpu_cores='750m'))
        if plan.diff() != [{'field':'cpu_cores', 'current':int(proxy.GetAll('org.freedesktop.systemd1.Service')['CPUQuotaPerSecUSec']), 'desired':750000}]:
            raise QualificationError('unexpected dry-run CPU quota plan')
        if plan.to_dict().get('runtime_only') is not True:
            raise QualificationError('systemd plan does not declare runtime-only')
        result = plan.apply(ownership_confirmed=True)
        if result.get('status') != 'applied' or int(proxy.GetAll('org.freedesktop.systemd1.Service')['CPUQuotaPerSecUSec']) != 750000:
            raise QualificationError('systemd runtime CPU quota readback failed')
        if adapter.plan(ResourcePolicy(cpu_cores='750m')).apply(True).get('status') != 'no-op':
            raise QualificationError('systemd re-plan was not a no-op')
        print('systemd user transient={0} invocation={1} runtime_cpu=750000 replan=no-op'.format(name, invocation))
    except Exception as exc:
        raise QualificationError('systemd user-manager qualification unavailable or failed (no privilege fallback): {0}'.format(exc))
    finally:
        # Stop only this random unit after resolving its current invocation again.
        if name is not None and invocation is not None and manager is not None:
            try:
                path = manager.GetUnit(name)
                current = dbus.Interface(bus.get_object('org.freedesktop.systemd1', path),
                                         'org.freedesktop.DBus.Properties').GetAll('org.freedesktop.systemd1.Unit')
                current_id = ''.join('%02x' % int(n) for n in current.get('InvocationID', []))
                if current.get('Id') != name or current_id != invocation:
                    raise QualificationError('refusing to stop a replacement service')
                if current.get('ActiveState') not in ('active', 'inactive'):
                    raise QualificationError('unexpected transient unit state during cleanup')
                if current.get('ActiveState') == 'active':
                    manager.StopUnit(name, 'replace')
                    def stopped_or_gone():
                        try:
                            new_path = manager.GetUnit(name)
                            props = dbus.Interface(bus.get_object('org.freedesktop.systemd1', new_path),
                                                   'org.freedesktop.DBus.Properties')
                            state = props.GetAll('org.freedesktop.systemd1.Unit')
                            new_id = ''.join('%02x' % int(n) for n in state.get('InvocationID', []))
                            if state.get('Id') != name or new_id != invocation:
                                raise QualificationError('transient unit name now resolves to another invocation')
                            return state.get('ActiveState') == 'inactive'
                        except dbus.exceptions.DBusException as error:
                            if str(error.get_dbus_name()) in (
                                    'org.freedesktop.systemd1.NoSuchUnit',
                                    'org.freedesktop.DBus.Error.UnknownObject'):
                                return True
                            raise
                    _wait(stopped_or_gone, 'exact transient systemd service stop', timeout=10)
            except Exception as exc:
                raise QualificationError('could not safely confirm cleanup of exact user transient: {0}'.format(exc))


def run():
    _require_environment()
    import libvirt
    from cgroupspy.managers import LibvirtManager
    from cgroupspy.policies import ResourcePolicy
    conn = libvirt.openReadOnly('qemu:///system')
    if conn is None: raise QualificationError('cannot open read-only libvirt connection')
    writer = None
    created = False
    ident, name = str(uuid.uuid4()), 'cgq' + uuid.uuid4().hex[:12]
    try:
        if conn.getURI() != 'qemu:///system' or conn.listAllDomains():
            raise QualificationError('unexpected libvirt URI or existing domain; refusing')
        if _lookup(conn, libvirt, ident) is not None:
            raise QualificationError('random transient UUID unexpectedly exists')
        writer = libvirt.open('qemu:///system')
        if writer is None: raise QualificationError('cannot open libvirt write connection')
        domain = writer.createXML(_domain_xml(name, ident), libvirt.VIR_DOMAIN_START_PAUSED)
        created = True
        if domain.UUIDString().lower() != ident or domain.name() != name or domain.isPersistent():
            raise QualificationError('new libvirt domain identity/persistence check failed')
        adapter = LibvirtManager(domain, ident)
        before = domain.schedulerParametersFlags(libvirt.VIR_DOMAIN_AFFECT_LIVE)
        period = int(before['global_period'])
        quota = (period * 3) // 4
        if quota < 1000 or quota * 4 != period * 3:
            raise QualificationError('libvirt period cannot represent the exact 750m quota safely')
        plan = adapter.plan(ResourcePolicy(cpu_cores=0.75))
        if plan.diff() != [{'field':'cpu_cores', 'current':(int(before['global_quota']), period), 'desired':(quota, period)}]:
            raise QualificationError('unexpected libvirt dry-run quota plan')
        result = plan.apply(ownership_confirmed=True)
        after = domain.schedulerParametersFlags(libvirt.VIR_DOMAIN_AFFECT_LIVE)
        if result.get('status') != 'applied' or int(after['global_quota']) != quota or int(after['global_period']) != period:
            raise QualificationError('libvirt live global quota/period readback failed')
        if adapter.plan(ResourcePolicy(cpu_cores=0.75)).apply(True).get('status') != 'no-op':
            raise QualificationError('libvirt re-plan was not a no-op')
        if domain.UUIDString().lower() != ident or domain.name() != name or domain.isPersistent():
            raise QualificationError('libvirt object identity changed or became persistent')
        print('libvirt transient={0} uuid={1} persistent=false global_quota={2} period={3} replan=no-op'.format(name, ident, after['global_quota'], after['global_period']))
        _systemd_check()
    finally:
        try:
            if created: _cleanup(writer, libvirt, ident, name)
        finally:
            if writer is not None: writer.close()
            conn.close()


if __name__ == '__main__':
    try:
        run()
        print('manager transients cleanup=verified')
    except Exception as exc:
        print('manager qualification FAILED: {0}'.format(exc), file=sys.stderr)
        raise
