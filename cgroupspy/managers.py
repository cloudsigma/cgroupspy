"""Explicit, runtime-only coordination through manager-native APIs."""
from __future__ import absolute_import

from decimal import Decimal

from .policies import PolicyError, ApplyError

try:
    _INTS = (int, long)
except NameError:
    _INTS = (int,)


def _memory_bytes(value):
    if isinstance(value, bool):
        raise PolicyError('Invalid memory limit')
    if isinstance(value, _INTS):
        n = value
    elif isinstance(value, str):
        # ResourcePolicy accepts parsed values; manager bridge requires byte count.
        from .units import parse_bytes
        n = parse_bytes(value)
    else:
        raise PolicyError('Memory limit must be exact bytes or a size string')
    if n <= 0:
        raise PolicyError('Memory limit must be positive')
    return n


class ManagerPlan(object):
    """Preflighted manager plan. apply() is explicit and never persists config."""
    def __init__(self, kind, target, identity, operations, current, preflight):
        self.kind, self.target, self.identity = kind, target, identity
        self.operations, self.current, self._preflight = tuple(operations), dict(current), preflight

    def diff(self):
        return [{'field': k, 'current': self.current[k], 'desired': v}
                for k, v in self.operations if self.current[k] != v]

    def to_dict(self):
        return {'manager': self.kind, 'identity': self.identity, 'diff': self.diff(),
                'runtime_only': True}

    def apply(self, ownership_confirmed=False):
        if ownership_confirmed is not True:
            raise PolicyError('Caller must explicitly confirm manager ownership')
        if self._preflight() != self.identity:
            raise PolicyError('Manager target identity or state changed since planning')
        for field, unused in self.operations:
            if self.target._manager_read(field) != self.current[field]:
                raise PolicyError('Manager property drift for %s' % field)
        changes = self.diff()
        if not changes:
            return {'status': 'no-op', 'completed': [], 'changed': []}
        completed, changed = [], []
        for field, value in self.operations:
            if self.current[field] == value:
                completed.append(field)
                continue
            try:
                if self._preflight() != self.identity:
                    raise PolicyError('Manager target identity changed before write')
                self.target._manager_apply(field, value)
                completed.append(field)
                if self.target._manager_read(field) != value:
                    raise IOError('Manager readback mismatch')
                changed.append(field)
            except Exception as exc:
                raise ApplyError('Manager policy partially failed at %s: %s' % (field, exc),
                                 exc, completed, field)
        return {'status': 'applied' if changed else 'no-op',
                'completed': completed, 'changed': changed}


class LibvirtManager(object):
    """Live-domain memory cap via libvirt Domain.setMemoryFlags; no CPU mapping."""
    def __init__(self, domain, expected_uuid):
        if not expected_uuid:
            raise PolicyError('Exact expected guest UUID is required')
        self.domain, self.expected_uuid = domain, str(expected_uuid)

    def _identity(self):
        if str(self.domain.UUIDString()) != self.expected_uuid:
            return None
        try:
            ident = self.domain.ID()
        except Exception:
            return None
        if isinstance(ident, bool) or not isinstance(ident, _INTS) or ident < 0:
            return None
        return (self.expected_uuid, ident)

    def plan(self, policy):
        if set(policy.values) - set(('memory_max',)):
            raise PolicyError('Libvirt adapter supports only memory_max; CPU total quota is unavailable')
        ident = self._identity()
        if ident is None:
            raise PolicyError('Exact active libvirt domain identity required')
        desired = _memory_bytes(policy.values['memory_max']) if 'memory_max' in policy.values else None
        current = {'memory_max': int(self.domain.maxMemory()) * 1024}
        operations = [] if desired is None else [('memory_max', desired)]
        return ManagerPlan('libvirt', self, ident, operations, current, self._identity)

    def _manager_read(self, field):
        return int(self.domain.maxMemory()) * 1024

    def _manager_apply(self, field, value):
        if field != 'memory_max' or value % 1024:
            raise PolicyError('Libvirt memory limit must be an exact whole KiB')
        import libvirt
        self.domain.setMemoryFlags(value // 1024, libvirt.VIR_DOMAIN_AFFECT_LIVE)


class SystemdManager(object):
    """Runtime property changes using systemd.Manager.SetUnitProperties."""
    def __init__(self, manager, properties, unit, invocation_id):
        if not unit or not invocation_id:
            raise PolicyError('Exact unit name and invocation ID are required')
        self.manager, self.properties = manager, properties
        self.unit, self.invocation_id = str(unit), str(invocation_id)
        self._path = self.manager.GetUnit(self.unit)

    def _unit_props(self):
        return self.properties.GetAll(self._path, 'org.freedesktop.systemd1.Unit')

    def _identity(self):
        try:
            p = self._unit_props()
            if str(p.get('Id')) != self.unit or str(p.get('InvocationID')) != self.invocation_id:
                return None
            if str(p.get('ActiveState')) != 'active':
                return None
            return (self.unit, self.invocation_id, str(self._path))
        except Exception:
            return None

    def _service_props(self):
        return self.properties.GetAll(self._path, 'org.freedesktop.systemd1.Service')

    def plan(self, policy):
        if set(policy.values) - set(('cpu_cores', 'memory_max')):
            raise PolicyError('systemd adapter supports only cpu_cores and memory_max')
        ident = self._identity()
        if ident is None:
            raise PolicyError('Exact active systemd unit invocation required')
        p = self._unit_props()
        current = {}
        operations = []
        if 'cpu_cores' in policy.values:
            cores = policy.values['cpu_cores']
            if cores == 'max':
                raise PolicyError('Unlimited CPU requests are not accepted')
            # CPUQuotaPerSecUSec is a normalized quota over one second.
            current['cpu_cores'] = Decimal(int(p['CPUQuotaPerSecUSec'])) / Decimal(1000000)
            desired = Decimal(str(cores))
            if desired * 1000000 != int(desired * 1000000):
                raise PolicyError('CPU quota must be an exact microsecond per second')
            operations.append(('cpu_cores', desired))
        if 'memory_max' in policy.values:
            current['memory_max'] = int(p['MemoryMax'])
            operations.append(('memory_max', _memory_bytes(policy.values['memory_max'])))
        return ManagerPlan('systemd', self, ident, operations, current, self._identity)

    def _manager_read(self, field):
        p = self._unit_props()
        if field == 'cpu_cores':
            return Decimal(int(p['CPUQuotaPerSecUSec'])) / Decimal(1000000)
        return int(p['MemoryMax'])

    def _manager_apply(self, field, value):
        if field == 'cpu_cores':
            if value * 1000000 != int(value * 1000000):
                raise PolicyError('CPU quota is not representable exactly')
            prop, raw = 'CPUQuotaPerSecUSec', int(value * 1000000)
        else:
            prop, raw = 'MemoryMax', int(value)
        # systemd Manager.SetUnitProperties(s,b,a(sv)); runtime=True prevents persistence.
        self.manager.SetUnitProperties(self.unit, True, [(prop, raw)])
