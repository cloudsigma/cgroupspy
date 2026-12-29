"""Fail-closed declarative cgroup v2 resource policies.

Planning is read-only. Applying requires a caller-confirmed unmanaged,
explicitly delegated and writable native v2 subtree; this is not a privilege
boundary or a transaction. VM inventory records are inspection-only.
"""
from __future__ import absolute_import

import errno
import os
import re
import stat
from decimal import Decimal

try:
    _INTEGER_TYPES = (int, long)
    _TEXT_TYPES = (str, unicode)
except NameError:
    _INTEGER_TYPES = (int,)
    _TEXT_TYPES = (str,)

from . import v2
from .units import parse_bytes, parse_cpu, parse_rate


_FIELDS = ('cpu_cores', 'memory_max', 'memory_high', 'device', 'read_iops',
           'write_iops', 'read_bps', 'write_bps', 'cpus', 'cpu_weight', 'pids_max')
_DEVICE = re.compile(r'^[0-9]+:[0-9]+\Z')
_CPUSET = re.compile(r'^[0-9]+(?:-[0-9]+)?(?:,[0-9]+(?:-[0-9]+)?)*\Z')


class PolicyError(Exception):
    pass


class ApplyError(PolicyError):
    """A field failed after zero or more fields may have been applied."""
    def __init__(self, message, original_error=None, completed=None, failed_field=None):
        PolicyError.__init__(self, message)
        self.original_error = original_error
        self.completed = tuple(completed or ())
        self.failed_field = failed_field


class ApplyResult(object):
    def __init__(self, status, completed=(), changed=(), message=None):
        self.status, self.completed, self.changed, self.message = status, tuple(completed), tuple(changed), message

    def to_dict(self):
        return {'status': self.status, 'completed': list(self.completed),
                'changed': list(self.changed), 'message': self.message}


class ResourcePolicy(object):
    """Sparse policy. ``None`` omits a field; string ``'max'`` means unlimited."""
    def __init__(self, cpu_cores=None, memory_max=None, memory_high=None, device=None,
                 read_iops=None, write_iops=None, read_bps=None, write_bps=None,
                 cpus=None, cpu_weight=None, pids_max=None):
        self.values = dict((k, v) for k, v in locals().items()
                           if k in _FIELDS and v is not None)
        self._validate()

    def _validate(self):
        v = self.values
        if 'cpu_cores' in v and v['cpu_cores'] != 'max':
            cores = parse_cpu(v['cpu_cores'])
            if cores < 0.01:
                raise ValueError('Requested CPU share is below the policy minimum of 0.01 cores')
            v['cpu_cores'] = cores
        for key in ('memory_max', 'memory_high'):
            if key in v and v[key] != 'max':
                v[key] = _positive_int(parse_bytes(v[key]), key)
        high, maximum = v.get('memory_high'), v.get('memory_max')
        if high not in (None, 'max') and maximum not in (None, 'max') and high > maximum:
            raise ValueError('memory_high cannot exceed memory_max')
        for key in ('read_bps', 'write_bps'):
            if key in v and v[key] != 'max':
                rate = parse_rate(v[key])
                if rate <= 0 or int(rate) != rate:
                    raise ValueError('I/O limits must be positive whole bytes/s or max')
                v[key] = int(rate)
        for key in ('read_iops', 'write_iops', 'pids_max'):
            if key in v and v[key] != 'max':
                v[key] = _positive_int(v[key], key)
        if 'device' in v:
            if not isinstance(v['device'], _TEXT_TYPES) or not _DEVICE.match(v['device']):
                raise ValueError('device must be major:minor')
            v['device'] = ':'.join(str(int(n)) for n in v['device'].split(':'))
        if 'cpu_weight' in v:
            if _positive_int(v['cpu_weight'], 'cpu_weight') > 10000:
                raise ValueError('cpu_weight must be 1..10000')
        if 'cpus' in v:
            cpus = v['cpus']
            if not isinstance(cpus, _TEXT_TYPES) or not _CPUSET.match(cpus):
                raise ValueError('cpus must be a nonempty CPU list')
            previous = -2
            for item in cpus.split(','):
                parts = item.split('-')
                first, last = int(parts[0]), int(parts[-1])
                if (last > 1048575 or first <= previous + 1 or
                        (len(parts) == 2 and first >= last) or
                        any(str(int(n)) != n for n in parts)):
                    raise ValueError('Expected canonical, bounded CPU ranges')
                previous = last
        if any(k in v for k in ('read_iops', 'write_iops', 'read_bps', 'write_bps')) and 'device' not in v:
            raise ValueError('I/O limits require device')

    def to_dict(self):
        return dict(self.values)

    def plan(self, vm_or_v2node):
        node, readonly = _resolve(vm_or_v2node)
        original = _identity(node) if node is not None else None
        operations, current, warnings = [], {}, []
        if node is None:
            warnings.append('No current native v2 node; inspection and mutation unavailable')
        elif readonly:
            warnings.append('VM inventory is read-only; use the workload manager')
        elif not node.tree.writable or not node.tree.delegated or _managed_path(node.full_path):
            readonly = True
            warnings.append('Only caller-owned writable delegated subtrees can be modified')
        for field, filename, desired, device in _operations(self.values):
            if node is not None:
                try:
                    raw = node.read_raw(filename).strip()
                    current[field] = _read_value(filename, raw, device)
                    if filename == 'io.max':
                        desired = _merge_io(desired, current[field])
                    elif filename == 'cpu.max':
                        desired = _cpu_command(desired, _parse_cpu_max(raw)[1])
                    elif field in ('memory_max', 'memory_high') and desired != 'max':
                        try:
                            usage = int(node.read_raw('memory.current'))
                        except (IOError, OSError, ValueError):
                            warnings.append('Memory usage unavailable; check reclaim risk before applying')
                        else:
                            if int(desired) < usage:
                                warnings.append('%s below current usage: reclaim or OOM is possible' % field)
                except (IOError, OSError, ValueError, TypeError) as exc:
                    current[field] = {'status': 'unavailable', 'reason': str(exc)}
                    warnings.append('%s unavailable: %s' % (field, exc))
            operations.append((field, filename, desired, device))
        old_max = current.get('memory_max')
        maximum = self.values.get('memory_max')
        if ('memory_high' in self.values and isinstance(old_max, _TEXT_TYPES)
                and old_max.isdigit() and (maximum == 'max' or int(maximum) > int(old_max))):
            operations.sort(key=lambda op: 0 if op[0] == 'memory_max' else 1)
        if node is not None and (original is None or _identity(node) != original):
            raise PolicyError('Target changed during planning')
        return PolicyPlan(node, operations, current, warnings, readonly, original)


def _positive_int(value, label):
    if isinstance(value, bool) or not isinstance(value, _INTEGER_TYPES) or value <= 0:
        raise ValueError('%s must be a positive integer' % label)
    return value


def _parse_cpu_max(raw):
    quota, period = raw.split()
    if not 1000 <= int(period) <= 1000000:
        raise ValueError('Invalid cpu.max period')
    return (None if quota == 'max' else int(quota)), int(period)


def _cpu_command(cores, period):
    if cores == 'max':
        return 'max %d' % period
    quota = Decimal(str(cores)) * period
    if quota < 1000 or quota != int(quota):
        raise ValueError('CPU quota must be a whole number of at least 1000 microseconds')
    return '%d %d' % (int(quota), period)


def _managed_path(path):
    # Path checks are conservative guardrails, not proof of ownership.
    parts = path.lower().split('/')
    return any(p.endswith(('.scope', '.slice', '.service', '.libvirt-qemu')) or
               p in ('libvirt', 'qemu') or p.startswith('machine-qemu') for p in parts)


def _resolve(target):
    if isinstance(target, v2.V2Node): return target, False
    if hasattr(target, 'node') and hasattr(target, 'version'):
        node = getattr(target, 'node', None)
        stale = getattr(target, 'is_stale', False)
        if callable(stale): stale = stale()
        if stale: return None, True
        if getattr(target, 'version', None) == 2 and isinstance(node, v2.V2Node): return node, True
        return None, True
    return None, True


def _operations(values):
    ops = []
    if 'cpu_cores' in values:
        ops.append(('cpu_cores','cpu.max',values['cpu_cores'],None))
    for key in ('memory_high','memory_max'):
        if key in values: ops.append((key, 'memory.' + key[7:], str(values[key]), None))
    if 'cpus' in values: ops.append(('cpus','cpuset.cpus',values['cpus'],None))
    if 'cpu_weight' in values: ops.append(('cpu_weight','cpu.weight',str(values['cpu_weight']),None))
    if 'pids_max' in values: ops.append(('pids_max','pids.max',str(values['pids_max']),None))
    if any(k in values for k in ('read_iops','write_iops','read_bps','write_bps')):
        parts = [('read_bps', 'rbps'), ('write_bps', 'wbps'),
                 ('read_iops', 'riops'), ('write_iops', 'wiops')]
        command = ' '.join([values['device']] + ['%s=%s' % (io_key, values[key])
                                                  for key, io_key in parts if key in values])
        ops.append(('io_limits','io.max',command, values['device']))
    return ops


def _read_value(filename, raw, device):
    if filename == 'io.max':
        for line in raw.splitlines():
            p = line.split()
            if p and p[0] == device: return ' '.join(p)
        return device + ' rbps=max wbps=max riops=max wiops=max'
    return raw


def _merge_io(desired, current):
    wanted = dict(item.split('=', 1) for item in desired.split()[1:])
    existing = dict(item.split('=', 1) for item in current.split()[1:])
    return '%s rbps=%s wbps=%s riops=%s wiops=%s' % (
        desired.split()[0], wanted.get('rbps', existing.get('rbps', 'max')),
        wanted.get('wbps', existing.get('wbps', 'max')),
        wanted.get('riops', existing.get('riops', 'max')),
        wanted.get('wiops', existing.get('wiops', 'max')))


class PolicyPlan(object):
    def __init__(self, node, operations, current, warnings, readonly, identity):
        self.node, self.operations, self.current, self.warnings = node, tuple(operations), current, tuple(warnings)
        self.readonly = readonly
        self._identity = identity

    def diff(self):
        result = []
        for field, filename, desired, device in self.operations:
            old = self.current.get(field)
            different = old != desired
            if filename == 'io.max' and isinstance(old, _TEXT_TYPES):
                have = dict(item.split('=', 1) for item in old.split()[1:])
                want = dict(item.split('=', 1) for item in desired.split()[1:])
                different = any(have.get(k) != v for k, v in want.items())
            if different: result.append({'field':field, 'file':filename, 'current':old, 'desired':desired})
        return result

    def to_dict(self):
        return {'diff':self.diff(), 'warnings':list(self.warnings), 'read_only':self.readonly,
                'identity':self._identity}

    def apply(self, ownership_confirmed=False):
        if not self.operations:
            return ApplyResult('no-op')
        if ownership_confirmed is not True: raise PolicyError('Caller must explicitly confirm unmanaged ownership')
        if self.node is None or self.readonly: raise PolicyError('Only a direct native v2 subtree can be applied')
        tree = self.node.tree
        if not tree.writable or not tree.delegated: raise PolicyError('Target is not explicitly writable and delegated')
        if _managed_path(self.node.full_path): raise PolicyError('Refusing systemd/libvirt-managed scope')
        if _identity(self.node) is None or _identity(self.node) != self._identity: raise PolicyError('Target identity changed since planning')
        directory = tree._directory(self.node._parts)
        try:
            pinned = os.fstat(directory)
            if (pinned.st_dev, pinned.st_ino) != self._identity: raise PolicyError('Target identity changed before apply')
            # Resolve and validate every command before the first write.
            commands = []
            for field, filename, desired, device in self.operations:
                if _identity(self.node) != self._identity: raise PolicyError('Target identity changed during preflight')
                prior = self.current.get(field)
                if isinstance(prior, dict): raise PolicyError('Precondition unavailable for %s' % field)
                now = _read_value(filename, _read_fd(directory, filename).strip(), device)
                if now != prior: raise PolicyError('Precondition drift for %s' % field)
                if field == 'cpu_cores':
                    quota, period = _parse_cpu_max(now)
                    if isinstance(desired, _TEXT_TYPES) and len(desired.split()) == 2:
                        if int(desired.split()[1]) != period: raise PolicyError('cpu.max period changed since planning')
                    else: desired = _cpu_command(desired, period)
                commands.append((field, filename, desired, device, now))
            changed, completed = [], []
            for field, filename, desired, device, prior in commands:
                try:
                    if _identity(self.node) != self._identity: raise PolicyError('Target identity changed before %s' % field)
                    if filename == 'io.max':
                        have = dict(item.split('=', 1) for item in prior.split()[1:])
                        want = dict(item.split('=', 1) for item in desired.split()[1:])
                        if all(have.get(k) == v for k, v in want.items()):
                            completed.append(field); continue
                    elif prior == desired:
                        completed.append(field); continue
                    if _read_value(filename, _read_fd(directory, filename).strip(), device) != prior:
                        raise PolicyError('Concurrent change for %s' % field)
                    _write_fd(directory, filename, desired)
                    actual = _read_value(filename, _read_fd(directory, filename).strip(), device)
                    if filename == 'io.max':
                        got = actual.split(); expected = dict(item.split('=', 1) for item in desired.split()[1:])
                        observed = dict(item.split('=', 1) for item in got[1:])
                        if got[0] != desired.split()[0] or any(observed.get(k) != v for k, v in expected.items()):
                            raise IOError('per-device io.max readback mismatch: %s' % actual)
                    elif actual != desired: raise IOError('readback mismatch: expected %s, got %s' % (desired, actual))
                    changed.append(field); completed.append(field)
                except Exception as exc:
                    original = getattr(exc, 'original_error', exc)
                    raise ApplyError('Policy apply partially failed at %s: %s' % (field, exc), original, completed, field)
            return ApplyResult('applied' if changed else 'no-op', completed, changed)
        finally:
            os.close(directory)


def _read_fd(directory, filename):
    filename = v2._filename(filename)
    descriptor = v2._open_at(directory, filename, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0))
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode): raise IOError(errno.EINVAL, 'Expected regular cgroup interface')
        chunks = []
        while True:
            chunk = os.read(descriptor, 65536)
            if not chunk: break
            chunks.append(chunk)
        return b''.join(chunks).decode('ascii')
    finally: os.close(descriptor)


def _write_fd(directory, filename, value):
    filename = v2._filename(filename)
    if any(char in value for char in '\n\r\x00'): raise ValueError('Invalid control record')
    descriptor = v2._open_at(directory, filename, os.O_WRONLY | os.O_TRUNC | getattr(os, 'O_NONBLOCK', 0))
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode): raise IOError(errno.EINVAL, 'Expected regular cgroup interface')
        flags = v2.fcntl.fcntl(descriptor, v2.fcntl.F_GETFL)
        v2.fcntl.fcntl(descriptor, v2.fcntl.F_SETFL, flags & ~getattr(os, 'O_NONBLOCK', 0))
        data = (value + '\n').encode('ascii')
        written = os.write(descriptor, data)
        if written != len(data): raise IOError(errno.EIO, 'Short cgroup control write')
    finally: os.close(descriptor)


def _identity(node):
    try:
        fd = node.tree._directory(node._parts)
        try:
            st = os.fstat(fd)
            return (st.st_dev, st.st_ino)
        finally: os.close(fd)
    except (IOError, OSError): return None
