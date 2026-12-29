"""Explicit, runtime-only coordination through manager-native APIs."""
from __future__ import absolute_import

from decimal import Decimal
from .policies import PolicyError, ApplyError

try:
    _INTS = (int, long)
except NameError:
    _INTS = (int,)


def _invocation_hex(value):
    if isinstance(value, str):
        text = value.lower().replace('-', '')
        if len(text) == 32 and all(c in '0123456789abcdef' for c in text): return text
        if len(value) == 16:
            return ''.join('%02x' % ord(c) for c in value)
        return ''
    try:
        octets = list(value)
        octets = [ord(n) if isinstance(n, str) and len(n) == 1 else n for n in octets]
    except Exception:
        return ''
    if len(octets) != 16 or any(isinstance(n, bool) or not isinstance(n, _INTS) or n < 0 or n > 255 for n in octets):
        return ''
    return ''.join('%02x' % n for n in octets)


def _memory_bytes(value):
    if isinstance(value, bool): raise PolicyError('Invalid memory limit')
    if isinstance(value, _INTS): n = value
    elif isinstance(value, str):
        from .units import parse_bytes
        n = parse_bytes(value)
    else: raise PolicyError('Memory limit must be exact bytes or a size string')
    # systemd uses UINT64_MAX as the sentinel for "infinity", not a finite limit.
    if n <= 0 or n >= 18446744073709551615:
        raise PolicyError('Memory limit must be a positive finite systemd uint64')
    return n


def _cpu_cores(value):
    if value == 'max': raise PolicyError('Unlimited CPU requests are not accepted')
    try: cores = Decimal(str(value))
    except Exception: raise PolicyError('Invalid CPU quota')
    if not cores.is_finite() or cores < Decimal('0.01'):
        raise PolicyError('CPU quota is below policy minimum')
    return cores


class ManagerPlan(object):
    """Preflighted manager plan. apply() is explicit and never persists config."""
    def __init__(self, kind, target, identity, operations, current, preflight):
        self.kind, self.target, self.identity = kind, target, identity
        self.operations, self.current, self._preflight = tuple(operations), dict(current), preflight

    def diff(self):
        return [{'field': k, 'current': str(self.current[k]) if isinstance(self.current[k], Decimal) else self.current[k],
                 'desired': str(v) if isinstance(v, Decimal) else v}
                for k, v in self.operations if self.current[k] != v]

    def to_dict(self):
        return {'manager': self.kind, 'identity': self.identity, 'diff': self.diff(), 'runtime_only': True}

    def apply(self, ownership_confirmed=False):
        if ownership_confirmed is not True: raise PolicyError('Caller must explicitly confirm manager ownership')
        if self._preflight() != self.identity: raise PolicyError('Manager target identity or state changed since planning')
        for field, unused in self.operations:
            if self.target._manager_read(field) != self.current[field]:
                raise PolicyError('Manager property drift for %s' % field)
        changes = self.diff()
        if not changes: return {'status': 'no-op', 'completed': [], 'changed': []}
        completed, changed = [], []
        for field, value in self.operations:
            if self.current[field] == value:
                completed.append(field); continue
            try:
                if self._preflight() != self.identity: raise PolicyError('Manager target identity changed before write')
                if self.target._manager_read(field) != self.current[field]: raise PolicyError('Manager property drift for %s' % field)
                self.target._manager_apply(field, value)
                completed.append(field)
                if self._preflight() != self.identity: raise PolicyError('Manager identity changed after write')
                if self.target._manager_read(field) != value: raise IOError('Manager readback mismatch')
                changed.append(field)
            except Exception as exc:
                raise ApplyError('Manager policy partially failed at %s: %s' % (field, exc), exc, completed, field)
        return {'status': 'applied' if changed else 'no-op', 'completed': completed, 'changed': changed}


class LibvirtManager(object):
    """Total-domain CPU quota via scheduler global_quota/global_period."""
    def __init__(self, domain, expected_uuid):
        if not expected_uuid: raise PolicyError('Exact expected guest UUID is required')
        self.domain, self.expected_uuid = domain, str(expected_uuid)

    def _identity(self):
        try:
            if str(self.domain.UUIDString()) != self.expected_uuid or not self.domain.isActive(): return None
            ident = self.domain.ID()
            if isinstance(ident, bool) or not isinstance(ident, _INTS) or ident < 0: return None
            return (self.expected_uuid, ident)
        except Exception: return None

    def _scheduler(self):
        import libvirt
        return self.domain.schedulerParametersFlags(libvirt.VIR_DOMAIN_AFFECT_LIVE)

    def _read_quota(self):
        params = self._scheduler()
        if 'global_quota' not in params or 'global_period' not in params:
            raise PolicyError('Libvirt total-domain global quota parameters unavailable')
        quota, period = int(params['global_quota']), int(params['global_period'])
        if quota == 0 or quota < -1 or period <= 0: raise PolicyError('Invalid libvirt global quota/period')
        return (quota, period)

    def plan(self, policy):
        if set(policy.values) - set(('cpu_cores',)):
            raise PolicyError('Libvirt adapter supports only total-domain cpu_cores')
        ident = self._identity()
        if ident is None: raise PolicyError('Exact active libvirt domain identity required')
        quota, period = self._read_quota()
        operations = []
        if 'cpu_cores' in policy.values:
            desired = _cpu_cores(policy.values['cpu_cores'])
            micros = desired * period
            if micros != int(micros): raise PolicyError('CPU quota is not exactly representable at domain period')
            if int(micros) < 1000:
                raise PolicyError('Libvirt CPU quota must be at least 1000 microseconds')
            operations = [('cpu_cores', (int(micros), period))]
        current = {'cpu_cores': (quota, period)}
        return ManagerPlan('libvirt', self, ident, operations, current, self._identity)

    def _manager_read(self, field):
        if field != 'cpu_cores': raise PolicyError('Unsupported libvirt field')
        return self._read_quota()

    def _manager_apply(self, field, requested):
        quota, planned_period = requested
        if field != 'cpu_cores' or isinstance(quota, bool) or quota <= 0: raise PolicyError('Invalid global quota')
        if self._read_quota()[1] != planned_period: raise PolicyError('Libvirt global period changed')
        import libvirt
        self.domain.setSchedulerParametersFlags({'global_quota': quota}, libvirt.VIR_DOMAIN_AFFECT_LIVE)


class SystemdManager(object):
    """Runtime property changes through systemd.Manager and Properties D-Bus APIs."""
    def __init__(self, manager, properties, unit, invocation_id, uint64_factory=None):
        if not unit or not invocation_id: raise PolicyError('Exact unit name and invocation ID are required')
        if not (str(unit).endswith('.service') or str(unit).endswith('.scope')):
            raise PolicyError('Only service and scope units are supported')
        self.manager, self.properties = manager, properties
        self.unit, self.invocation_id = str(unit), _invocation_hex(invocation_id)
        if len(self.invocation_id) != 32 or not any(c != '0' for c in self.invocation_id):
            raise PolicyError('Invocation ID must be a nonzero 16-byte ID or 32 hex digits')
        self._path = self.manager.GetUnit(self.unit)
        if callable(self.properties):
            self.properties = self.properties(self._path)
        self._uint64_factory = uint64_factory

    def _props(self, interface):
        return self.properties.GetAll(interface)

    def _identity(self):
        try:
            p = self._props('org.freedesktop.systemd1.Unit')
            if str(p.get('Id')) != self.unit or _invocation_hex(p.get('InvocationID')) != self.invocation_id: return None
            if str(p.get('ActiveState')) != 'active': return None
            return (self.unit, self.invocation_id, str(self._path))
        except Exception: return None

    def _service_props(self):
        kind = 'Scope' if self.unit.endswith('.scope') else 'Service'
        return self._props('org.freedesktop.systemd1.' + kind)

    def plan(self, policy):
        if set(policy.values) - set(('cpu_cores', 'memory_max')):
            raise PolicyError('systemd adapter supports only cpu_cores and memory_max')
        ident = self._identity()
        if ident is None: raise PolicyError('Exact active systemd unit invocation required')
        props = self._service_props(); current, operations = {}, []
        if 'cpu_cores' in policy.values:
            if 'CPUQuotaPerSecUSec' not in props: raise PolicyError('systemd CPU quota property unavailable')
            desired = _cpu_cores(policy.values['cpu_cores'])
            raw = desired * 1000000
            if raw != int(raw): raise PolicyError('CPU quota must be exact integer microseconds per second')
            if int(raw) <= 0 or int(raw) >= 18446744073709551615:
                raise PolicyError('CPU quota is outside systemd unsigned 64-bit range')
            current['cpu_cores'] = int(props['CPUQuotaPerSecUSec'])
            operations.append(('cpu_cores', int(raw)))
        if 'memory_max' in policy.values:
            if 'MemoryMax' not in props: raise PolicyError('systemd MemoryMax unavailable')
            current['memory_max'] = int(props['MemoryMax'])
            operations.append(('memory_max', _memory_bytes(policy.values['memory_max'])))
        return ManagerPlan('systemd', self, ident, operations, current, self._identity)

    def _manager_read(self, field):
        props = self._service_props()
        name = 'CPUQuotaPerSecUSec' if field == 'cpu_cores' else 'MemoryMax'
        if name not in props: raise PolicyError('systemd property unavailable: ' + name)
        return int(props[name])

    def _manager_apply(self, field, value):
        if isinstance(value, bool) or not isinstance(value, _INTS) or value <= 0 or value >= 18446744073709551615:
            raise PolicyError('Invalid systemd unsigned 64-bit limit')
        name = 'CPUQuotaPerSecUSec' if field == 'cpu_cores' else 'MemoryMax'
        factory = self._uint64_factory
        if factory is None:
            import dbus
            factory = dbus.UInt64
        self.manager.SetUnitProperties(self.unit, True, [(name, factory(value))])
