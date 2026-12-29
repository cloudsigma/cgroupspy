"""Read-only, JSON-safe resource snapshots and monotonic deltas."""
from __future__ import absolute_import
import ctypes
import errno
import json
import math
import os
import time
from contextlib import contextmanager

from . import v2
from .utils import to_text


def _clock():
    fn = getattr(time, 'monotonic', None)
    if fn is not None:
        return fn()
    # ctypes keeps the clock monotonic on Linux/Python 2.7 too.
    fn = getattr(time, 'clock_gettime', None)
    clock = getattr(time, 'CLOCK_MONOTONIC', None)
    if fn is not None and clock is not None:
        return fn(clock)
    try:
        class Timespec(ctypes.Structure):
            _fields_ = [('tv_sec', ctypes.c_long), ('tv_nsec', ctypes.c_long)]
        ts = Timespec()
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.clock_gettime(1, ctypes.byref(ts)) == 0:
            return float(ts.tv_sec) + float(ts.tv_nsec) / 1000000000.0
    except (AttributeError, OSError, ctypes.ArgumentError):
        # Legacy libc may not export clock_gettime; reject nonpositive deltas below.
        return time.time()
    return time.time()


_IO = (('rbytes', 'read_bytes_per_sec'), ('wbytes', 'write_bytes_per_sec'),
       ('rios', 'read_iops'), ('wios', 'write_iops'))
_FIELDS = frozenset(('cpu', 'memory', 'pressure', 'io', 'vcpus'))


def _status(exc):
    if exc.errno in (errno.EACCES, errno.EPERM):
        return 'denied'
    if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ENODEV, errno.EOPNOTSUPP):
        return 'unavailable'
    return 'error'


def _physical(node, controller):
    """Grouped v1 nodes have separate controller directories, not a full_path."""
    views = getattr(node, 'controllers', None)
    if views is None:
        return node
    view = views.get(controller.encode('ascii'), views.get(controller))
    return getattr(view, 'node', view)


def _read(node, filename, parser):
    try:
        if hasattr(node, 'read_raw'):
            raw = node.read_raw(filename)
        else:
            backing = _physical(node, filename.partition('.')[0])
            if backing is None:
                return None, 'unavailable'
            root = backing.full_path
            name = filename.encode('ascii') if isinstance(root, bytes) else filename
            with open(os.path.join(root, name), 'rb') as stream:
                raw = stream.read().decode('ascii')
        return parser(raw.strip()), 'available'
    except (IOError, OSError) as exc:
        return None, _status(exc)
    except (ValueError, TypeError, IndexError, OverflowError):
        return None, 'error'


def _identity(node):
    """Describe all backing directories, without treating a missing inode as stable."""
    try:
        if isinstance(node, v2.V2Node):
            fd = node.tree._directory(node._parts)
            try:
                st = os.fstat(fd)
            finally:
                os.close(fd)
            return {'path': node.full_path, 'device': st.st_dev, 'inode': st.st_ino}
        paths = set(n.full_path for n in getattr(node, 'nodes', ()))
        if not paths:
            paths.add(node.full_path)
        entries = []
        for path in sorted(paths):
            st = os.stat(path)
            entries.append({'path': to_text(os.path.abspath(path)), 'device': st.st_dev,
                            'inode': st.st_ino})
        result = dict(entries[0])
        if len(entries) > 1:
            result['mounts'] = entries
        return result
    except (IOError, OSError, AttributeError, ValueError):
        return {'path': None, 'device': None, 'inode': None}


class _SampleDirectory(object):
    """Reuse the selected v2 directory for a single read batch only."""
    def __init__(self, node, fd):
        self.root_path = node.full_path
        self.fd = fd

    def _directory(self, parts):
        if parts:
            raise ValueError('Cannot traverse from a sample')
        return os.dup(self.fd)


@contextmanager
def _sample_node(node, generation):
    if not isinstance(node, v2.V2Node):
        yield node
        return
    fd = node.tree._directory(node._parts)
    try:
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) != (generation['device'], generation['inode']):
            raise RuntimeError('cgroup changed before sampling')
        # Keep V2Node.read_raw validation, including no-follow and descriptor cleanup.
        yield v2.V2Node(_SampleDirectory(node, fd), ())
    finally:
        os.close(fd)


def _count(text):
    value = int(text)
    if value < 0:
        raise ValueError('negative counter')
    return value


def _stats(text):
    result = {}
    for line in text.splitlines():
        key, raw = line.split()
        if key in result:
            raise ValueError('duplicate counter')
        result[key] = _count(raw)
    return result


def _cpu_usage(node, unified):
    if unified:
        stats, status = _read(node, 'cpu.stat', _stats)
        stats = stats or {}
        usage = stats.get('usage_usec')
        if usage is None and status == 'available':
            status = 'unavailable'
        return usage, status, stats, 1000000.0
    usage, status = _read(node, 'cpuacct.usage', _count)
    stats, _ = _read(node, 'cpu.stat', _stats)
    return usage, status, stats or {}, 1000000000.0


def _quota(text):
    quota, period = text.split()
    period = _count(period)
    if not period:
        raise ValueError('zero CPU period')
    return (None if quota == 'max' else _count(quota)), period


def _cpu(node, unified, data):
    usage, status, stats, scale = _cpu_usage(node, unified)
    available = data['availability']
    available['cpu_usage'] = status
    quota = period = None
    if unified:
        pair, qs = _read(node, 'cpu.max', _quota)
        if pair is not None:
            quota, period = pair
            if quota is None:
                qs = 'unlimited'
        throttled = stats.get('throttled_usec')
    else:
        quota, qs = _read(node, 'cpu.cfs_quota_us', int)
        period, ps = _read(node, 'cpu.cfs_period_us', _count)
        if quota == -1:
            quota, qs = None, 'unlimited'
        elif qs == 'available' and (quota < 0 or not period):
            qs = ps if ps != 'available' else 'error'
        throttled = stats.get('throttled_time')
        if throttled is not None:
            throttled = throttled / 1000.0
    available['cpu_entitlement'] = qs
    periods, limited = stats.get('nr_periods'), stats.get('nr_throttled')
    data['cpu'] = {'usage_native': usage, 'usage_unit': 'usec' if unified else 'ns',
                   'periods': periods, 'throttled_periods': limited,
                   'throttled_usec': throttled, 'quota_us': quota, 'period_us': period,
                   'entitlement_cores': float(quota) / period if qs == 'available' else None,
                   'throttled_periods_pct': 100.0 * limited / periods
                   if periods and limited is not None else None}
    for key, value in (('cpu_usage_seconds', usage / scale if usage is not None else None),
                       ('throttled_usec', throttled), ('cpu_periods', periods),
                       ('throttled_periods', limited)):
        if value is not None:
            data['counters'][key] = value
            available[key] = 'available'
        else:
            available[key] = status if status != 'available' else 'unavailable'


def _memory(node, unified, data):
    current, cs = _read(node, 'memory.current' if unified else 'memory.usage_in_bytes', _count)
    if unified:
        limit, ls = _read(node, 'memory.max', v2._parse_limit)
        events, es = _read(node, 'memory.events', _stats)
        events = events or {}
    else:
        limit, ls = _read(node, 'memory.limit_in_bytes', int)
        if limit == -1:
            limit = None
        failcnt, fs = _read(node, 'memory.failcnt', _count)
        events, es = _read(node, 'memory.oom_control', _stats)
        events = events or {}
        if fs == 'available':
            events['failcnt'] = failcnt
    if ls == 'available' and limit is None:
        ls = 'unlimited'
    oom = events.get('oom_kill')
    if oom is not None:
        data['counters']['oom_kills'] = oom
    elif es == 'available':
        es = 'unavailable'
    data['memory'] = {'current_bytes': current, 'max_bytes': limit, 'oom_kills': oom,
                      'events': events}
    data['availability'].update({'memory_current_bytes': cs, 'memory_max_bytes': ls,
                                 'oom_kills': es})


def _psi(text):
    parsed = v2._pressure(text)
    for row in parsed.values():
        for name in ('avg10', 'avg60', 'avg300'):
            if name in row and not 0 <= row[name] <= 100:
                raise ValueError('invalid pressure')
        if 'total' in row:
            row['total'] = _count(row['total'])
    return parsed


def _legacy_io(text):
    values = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1] in ('Read', 'Write'):
            dev, op, val = parts
            values.setdefault(dev, {})[op] = _count(val)
    return values


def _io(node, unified, data):
    devices = {}
    if unified:
        raw, status = _read(node, 'io.stat', v2._keyed)
        for dev, values in (raw or {}).items():
            try:
                devices[dev] = dict((key, _count(values[key])) for key, _ in _IO if key in values)
            except (TypeError, ValueError):
                status = 'error'
    else:
        states = []
        for name, suffix in (('io_service_bytes', 'bytes'), ('io_serviced', 'ios')):
            raw, state = _read(node, 'blkio.throttle.' + name, _legacy_io)
            states.append(state)
            data['availability']['io_' + suffix] = state
            for dev, values in (raw or {}).items():
                for op, value in values.items():
                    devices.setdefault(dev, {})[op[0].lower() + suffix] = value
        status = next(s for s in ('available', 'error', 'denied', 'unavailable') if s in states)
    data['io'] = {'devices': devices}
    data['availability']['io'] = status


def _vcpu_samples(vm, unified):
    result = {}
    for idx, child in getattr(vm, 'vcpus_by_id', {}).items():
        generation = _identity(child)
        sample = {'availability': {}, 'counters': {}}
        _cpu(child, unified, sample)
        cpu = sample['cpu']
        status = sample['availability']['cpu_usage']
        if generation != _identity(child):
            cpu, status = {}, 'unavailable'
        result[str(idx)] = {'usage': cpu.get('usage_native'), 'unit': 'usec' if unified else 'ns',
                            'generation': generation, 'availability': status,
                            'usage_seconds': sample['counters'].get('cpu_usage_seconds') if cpu else None,
                            'quota_us': cpu.get('quota_us'), 'period_us': cpu.get('period_us'),
                            'entitlement_cores': cpu.get('entitlement_cores'),
                            'entitlement_status': sample['availability']['cpu_entitlement'] if cpu else 'unavailable',
                            'periods': cpu.get('periods'), 'throttled_periods': cpu.get('throttled_periods')}
    return result


def _stable(now, old):
    generation = now.get('generation') or {}
    return (generation.get('device') is not None and generation.get('inode') is not None
            and generation == old.get('generation'))


def _increase(after, before, valid):
    if valid and before is not None and after is not None and after >= before:
        return after - before
    return None


def _rate(after, before, elapsed, valid):
    change = _increase(after, before, valid)
    return float(change) / elapsed if change is not None else None


def _io_delta(now, old, elapsed, valid, result):
    current = now.get('io', {}).get('devices', {})
    previous = old.get('io', {}).get('devices', {})
    devices = result['io_devices'] = {}
    for dev in sorted(set(current) | set(previous)):
        a, b = previous.get(dev, {}), current.get(dev, {})
        rates = dict((key, _rate(b.get(raw), a.get(raw), elapsed, valid)) for raw, key in _IO)
        state = 'available'
        if dev not in previous or dev not in current:
            state = 'new_or_removed'
        elif not valid:
            state = 'invalid_interval'
        elif any(b[k] < a[k] for k, _ in _IO if k in a and k in b):
            state = 'reset'
        elif None in rates.values():
            state = 'unavailable'
        rates['availability'] = state
        devices[dev] = rates
    for _, key in _IO:
        values = [dev[key] for dev in devices.values()]
        result['io_' + key] = sum(values) if values and None not in values else None


class Snapshot(object):
    """One point-in-time sample. Read the interval counters with delta(before)."""
    def __init__(self, data):
        self._data = data

    def to_dict(self):
        return json.loads(json.dumps(self._data, allow_nan=False))

    def delta(self, before):
        old = before._data if isinstance(before, Snapshot) else before
        now = self._data
        elapsed = now['timestamp_monotonic'] - old['timestamp_monotonic']
        usable = elapsed > 0 and not math.isinf(elapsed)
        valid = (usable and _stable(now, old) and now['version'] == old.get('version')
                 and now.get('uuid') == old.get('uuid'))
        changes, rates = {}, {}
        for key, value in now['counters'].items():
            diff = _increase(value, old.get('counters', {}).get(key), valid)
            changes[key] = diff
            rates[key] = float(diff) / elapsed if diff is not None else None
        periods, limited = changes.get('cpu_periods'), changes.get('throttled_periods')
        result = {'interval_seconds': elapsed if usable else None, 'generation_stable': valid,
                  'counter_deltas': changes, 'rates': rates, 'availability': dict(now['availability']),
                  'cpu_cores': rates.get('cpu_usage_seconds'),
                  'cpu_percent': (100.0 * rates['cpu_usage_seconds']
                                  if rates.get('cpu_usage_seconds') is not None else None),
                  'oom_kills': changes.get('oom_kills'),
                  'throttled_usec': changes.get('throttled_usec'),
                  'throttled_periods_pct': 100.0 * limited / periods
                  if periods and limited is not None else None}
        _io_delta(now, old, elapsed, valid, result)
        a, b = old.get('memory', {}), now.get('memory', {})
        av, bv = a.get('current_bytes'), b.get('current_bytes')
        result['memory_current_bytes'] = bv
        result['memory_max_bytes'] = b.get('max_bytes')
        result['memory_current_delta_bytes'] = bv - av if valid and None not in (av, bv) else None
        stalls = result['pressure_stall_deltas_usec'] = {}
        for resource, current in now.get('pressure', {}).items():
            previous = old.get('pressure', {}).get(resource) or {}
            stalls[resource] = {}
            for row in ('some', 'full'):
                new = (current or {}).get(row, {}).get('total')
                prior = previous.get(row, {}).get('total')
                stalls[resource][row] = _increase(new, prior, valid)
        result['vcpu_rates'] = {}
        previous_vcpus = old.get('vcpus', {})
        current_vcpus = now.get('vcpus', {})
        result['vcpu_throttled_periods_pct'] = dict.fromkeys(previous_vcpus)
        for idx, current in current_vcpus.items():
            previous = previous_vcpus.get(idx, {})
            stable = valid and _stable(current, previous)
            result['vcpu_rates'][idx] = _rate(current.get('usage_seconds'), previous.get('usage_seconds'),
                                              elapsed, stable)
            periods = _increase(current.get('periods'), previous.get('periods'), stable)
            limited = _increase(current.get('throttled_periods'), previous.get('throttled_periods'), stable)
            result['vcpu_throttled_periods_pct'][idx] = (
                100.0 * limited / periods if periods and limited is not None and
                0 <= limited <= periods else None)
        return result


def snapshot(vm, fields=None):
    """Read selected VM resources without implicitly changing cgroup state."""
    selected = _FIELDS if fields is None else set(fields)
    if selected - _FIELDS:
        raise ValueError('Unknown snapshot field')
    if hasattr(vm, 'is_stale') and vm.is_stale():
        raise RuntimeError('VM cgroup was replaced; refresh the inventory')
    native = vm.node
    generation = _identity(native)
    version = int(vm.version)
    if version not in (1, 2):
        raise ValueError('Unsupported cgroup version')
    unified = version == 2
    data = {'version': version, 'name': to_text(vm.name), 'uuid': getattr(vm, 'uuid', None),
            'raw_path': to_text(getattr(vm, 'raw_path', '/')), 'generation': generation,
            'timestamp_monotonic': _clock(), 'availability': {}, 'counters': {}}
    with _sample_node(native, generation) as node:
        if 'cpu' in selected:
            _cpu(node, unified, data)
        if 'memory' in selected:
            _memory(node, unified, data)
        if 'pressure' in selected:
            pressure = data['pressure'] = {}
            for kind in ('cpu', 'memory', 'io'):
                value, state = _read(node, kind + '.pressure', _psi) if unified else (None, 'unavailable')
                pressure[kind] = value
                data['availability'][kind + '_pressure'] = state
            data['availability']['pressure'] = ('available' if any(pressure.values()) else 'unavailable')
        if 'io' in selected:
            _io(node, unified, data)
        if 'vcpus' in selected:
            data['vcpus'] = _vcpu_samples(vm, unified)
            data['availability']['vcpus'] = ('available' if any(
                c['usage'] is not None for c in data['vcpus'].values()) else 'unavailable')
    if generation != _identity(native) or (hasattr(vm, 'is_stale') and vm.is_stale()):
        raise RuntimeError('VM cgroup changed while sampling; refresh the inventory')
    return Snapshot(data)


def capabilities(vm):
    """Report per-interface native evidence without changing snapshot statuses."""
    if hasattr(vm, 'is_stale') and vm.is_stale():
        raise RuntimeError('VM cgroup was replaced; refresh the inventory')
    version = int(vm.version)
    if version not in (1, 2):
        raise ValueError('Unsupported cgroup version')
    native, unified = vm.node, version == 2
    generation = _identity(native)
    files = [('cpu_usage', 'cpu.stat' if unified else 'cpuacct.usage', _stats if unified else _count),
             ('cpu_limit', 'cpu.max' if unified else 'cpu.cfs_quota_us', _quota if unified else int),
             ('memory_current', 'memory.current' if unified else 'memory.usage_in_bytes', _count),
             ('memory_limit', 'memory.max' if unified else 'memory.limit_in_bytes', v2._parse_limit if unified else int),
             ('memory_events', 'memory.events' if unified else 'memory.oom_control', _stats)]
    if unified:
        files.extend((('pressure_cpu', 'cpu.pressure', _psi), ('pressure_memory', 'memory.pressure', _psi),
                      ('pressure_io', 'io.pressure', _psi), ('io', 'io.stat', v2._keyed)))
    else:
        files.extend((('memory_failcnt', 'memory.failcnt', _count),
                      ('io_bytes', 'blkio.throttle.io_service_bytes', _legacy_io),
                      ('io_operations', 'blkio.throttle.io_serviced', _legacy_io)))
    result = {}
    for key, filename, parser in files:
        try:
            if hasattr(native, 'read_raw'):
                raw = native.read_raw(filename)
            else:
                backing = _physical(native, filename.partition('.')[0])
                if backing is None:
                    result[key] = 'unavailable'
                    continue
                root = backing.full_path
                name = filename.encode('ascii') if isinstance(root, bytes) else filename
                with open(os.path.join(root, name), 'rb') as stream:
                    raw = stream.read().decode('ascii')
        except UnicodeDecodeError:
            result[key] = 'invalid'
            continue
        except (IOError, OSError) as exc:
            if exc.errno in (errno.EACCES, errno.EPERM):
                status = 'denied'
            elif exc.errno in (errno.ENODEV, errno.EOPNOTSUPP):
                status = 'unsupported'
            elif exc.errno in (errno.ENOENT, errno.ENOTDIR):
                status = 'unavailable'
            else:
                status = 'error'
            result[key] = status
            continue
        try:
            value = parser(raw.strip())
        except (ValueError, TypeError, IndexError, OverflowError):
            result[key] = 'invalid'
            continue
        status = 'available'
        if key == 'cpu_usage' and unified and value.get('usage_usec') is None:
            status = 'invalid'
        elif key == 'memory_events' and unified and not all(x in value for x in ('oom', 'oom_kill')):
            status = 'invalid'
        elif key == 'memory_events' and not unified and 'under_oom' not in value:
            status = 'invalid'
        elif key == 'cpu_limit' and not unified and value < -1:
            status = 'invalid'
        elif key == 'memory_limit' and not unified and value < -1:
            status = 'invalid'
        elif key == 'memory_limit' and unified and value is not None and value < 0:
            status = 'invalid'
        elif key == 'cpu_limit' and ((unified and value[0] is None) or (not unified and value == -1)):
            status = 'unlimited'
        elif key == 'memory_limit' and (value is None or (not unified and value == -1)):
            status = 'unlimited'
        result[key] = status
    if unified:
        result['memory_failcnt'] = 'unsupported'
    else:
        result.update({'pressure_cpu': 'unsupported', 'pressure_memory': 'unsupported', 'pressure_io': 'unsupported'})
    if generation != _identity(native) or (hasattr(vm, 'is_stale') and vm.is_stale()):
        raise RuntimeError('VM cgroup changed while checking capabilities; refresh the inventory')
    return result
