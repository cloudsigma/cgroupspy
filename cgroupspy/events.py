"""Read-only cgroup v2 lifecycle and pressure event monitoring.

``watch`` supports native cgroup v2 files only.  Kernel event polling is used
where available; a bounded polling interval is always retained as a fallback.
"""
from __future__ import absolute_import

import errno
import math
import os
import select
import stat
import time

from . import metrics, v2

try:
    text_type = unicode
except NameError:
    text_type = str


def _clock():
    return metrics._clock()


def _event(kind, values):
    values = dict(values)
    values['type'] = kind
    values['timestamp'] = _clock()
    return Event(kind, values['timestamp'], values)


class Event(object):
    """A JSON-safe event with ``type``, monotonic ``timestamp`` and payload."""
    def __init__(self, kind, timestamp, values):
        self.type = kind
        self.timestamp = timestamp
        self._values = values

    def to_dict(self):
        return dict(self._values)


class Watcher(object):
    """Context-managed, iterable watcher. ``poll`` returns one event or None."""
    def __init__(self, vm_or_node, timeout=1.0, psi=None, v1_poll=False):
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or
                math.isnan(timeout) or math.isinf(timeout) or timeout < 0):
            raise ValueError('timeout must be a non-negative number')
        node = getattr(vm_or_node, 'node', vm_or_node)
        if getattr(vm_or_node, 'is_stale', lambda: False)():
            raise ValueError('Cannot watch a stale VM')
        self._v1 = bool(getattr(vm_or_node, 'version', None) == 1 and v1_poll)
        if v1_poll and not self._v1:
            raise ValueError('v1_poll requires a version 1 VM record')
        if not isinstance(node, v2.V2Node) and not self._v1:
            raise NotImplementedError('events currently support native cgroup v2; v1 requires explicit opt-in')
        if self._v1:
            if psi:
                raise ValueError('PSI triggers are not supported for v1')
            if timeout <= 0:
                raise ValueError('v1 polling timeout must be positive')
            self.node = node
            self._vm = vm_or_node
            self.interval = min(max(float(timeout), 0.01), 60.0)
            self._closed, self._dirfd, self._fds = False, None, {}
            self._poller, self._psi, self._psi_by_fd = None, None, {}
            self._generation = metrics._identity(node)
            self._last = self._read_v1_state()
            self._pending, self._removed_reported = [], False
            return
        self.node = node
        self.interval = max(float(timeout), 0.01)
        self._closed = False
        self._dirfd = None
        self._fds = {}
        self._poller = select.poll() if hasattr(select, 'poll') else None
        self._psi = psi
        self._generation = None
        self._last = {}
        self._pending = []
        self._psi_by_fd = {}
        self._removed_reported = False
        try:
            self._dirfd = node.tree._directory(node._parts)
            st = os.fstat(self._dirfd)
            self._generation = (st.st_dev, st.st_ino)
            self._open_monitors()
            self._last = self._read_state()
            if psi:
                self._register_psi(psi)
        except BaseException:
            self.close()
            raise

    def _read_v1_state(self):
        state = {}
        views = getattr(self.node, 'controllers', {})
        view = views.get(b'memory', views.get('memory'))
        native = getattr(view, 'node', view)
        if native is None:
            return state
        views = getattr(self.node, 'controllers', {})
        candidates = [('memory', 'memory.failcnt'), ('memory', 'memory.oom_control'),
                      ('freezer', 'freezer.state')]
        for controller, filename in candidates:
            view = views.get(controller.encode('ascii'), views.get(controller))
            native = getattr(view, 'node', view)
            if native is None:
                continue
            try:
                root = native.full_path
                name = filename.encode('ascii') if isinstance(root, bytes) else filename
                with open(os.path.join(root, name), 'rb') as stream:
                    raw = stream.read().decode('ascii')
            except (IOError, OSError):
                continue
            if filename == 'freezer.state':
                value = raw.strip().lower()
                if value in ('frozen', 'thawed'):
                    state[filename] = 1 if value == 'frozen' else 0
                continue
            if filename.endswith('.failcnt'):
                try:
                    count = int(raw.strip())
                    if count >= 0:
                        state[filename] = count
                except (ValueError, TypeError):
                    # A malformed failure count is not a counter reset.
                    continue
                continue
            for row in raw.splitlines():
                parts = row.split()
                if len(parts) == 2 and parts[0] in ('under_oom', 'oom_kill'):
                    try:
                        count = int(parts[1])
                        if count >= 0:
                            state['memory.' + parts[0]] = count
                    except ValueError:
                        # Preserve usable fields even if one row is malformed.
                        continue
        return state

    def _open_file(self, name, flags=os.O_RDONLY):
        # V2Node's own descriptor helper preserves its anchored path semantics.
        fd = v2._open_at(self._dirfd, name, flags | getattr(os, 'O_NONBLOCK', 0))
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise IOError(errno.EINVAL, 'Expected regular cgroup interface')
            return fd
        except Exception:
            os.close(fd)
            raise

    def _open_monitors(self):
        # Stage handles until the complete set is ready. The watcher owns
        # them only on a successful handoff; partial setup stays local.
        opened = {}
        try:
            for name in ('cgroup.events', 'memory.events', 'memory.events.local'):
                try:
                    fd = self._open_file(name)
                except (IOError, OSError) as exc:
                    if exc.errno in (errno.ENOENT, errno.EOPNOTSUPP, errno.ENODEV):
                        continue
                    raise
                try:
                    if self._poller is not None:
                        try:
                            self._poller.register(fd, select.POLLPRI | select.POLLERR)
                        except (IOError, OSError, ValueError):
                            # Bounded state sampling still works without notifications.
                            pass
                    opened[name] = fd
                except BaseException:
                    os.close(fd)
                    raise
        except BaseException:
            for handle in opened.values():
                os.close(handle)
            raise
        self._fds = opened

    def _read_fd(self, fd):
        os.lseek(fd, 0, os.SEEK_SET)
        chunks = []
        while True:
            data = os.read(fd, 65536)
            if not data:
                break
            chunks.append(data)
        return b''.join(chunks).decode('ascii')

    def _read_state(self):
        state = {}
        for name, fd in self._fds.items():
            if name.startswith('psi:'):
                continue
            try:
                content = self._read_fd(fd)
            except (IOError, OSError):
                continue
            for row in content.splitlines():
                fields = row.split()
                if len(fields) != 2:
                    continue
                try:
                    value = int(fields[1])
                except ValueError:
                    continue
                key = name + ':' + fields[0]
                state[key] = value
        return state

    def _register_psi(self, psi):
        if not getattr(self.node.tree, 'writable', False) or not getattr(self.node.tree, 'delegated', False):
            raise IOError(errno.EPERM, 'PSI triggers require a writable, delegated v2 tree')
        if self._poller is None:
            raise NotImplementedError('PSI triggers require select.poll')
        if not isinstance(psi, dict) or not psi:
            raise ValueError('psi must map some/full to (threshold_usec, window_usec)')
        for resource, triggers in psi.items():
            if resource not in ('cpu.pressure', 'memory.pressure', 'io.pressure'):
                raise ValueError('Unsupported PSI resource')
            if isinstance(triggers, dict):
                triggers = [triggers]
            for trigger in triggers:
                if not isinstance(trigger, dict):
                    raise ValueError('PSI trigger must be a mapping')
                scope = trigger.get('scope')
                threshold, window = trigger.get('threshold_usec'), trigger.get('window_usec')
                if scope not in ('some', 'full'):
                    raise ValueError('PSI scope must be some or full')
                if any(isinstance(x, bool) or not isinstance(x, int) for x in (threshold, window)):
                    raise ValueError('PSI threshold and window must be integer usec')
                if window < 500000 or window > 10000000 or threshold <= 0 or threshold > window:
                    raise ValueError('PSI window must be 500000..10000000 usec and threshold must be <= window')
                key = 'psi:' + resource + ':' + scope
                if key in self._fds:
                    raise ValueError('Duplicate PSI resource/scope trigger')
                fd = self._open_file(resource, os.O_RDWR)
                try:
                    data = '{} {} {}\n'.format(scope, threshold, window).encode('ascii')
                    written = os.write(fd, data)
                    if written != len(data):
                        raise IOError(errno.EIO, 'Short write while installing PSI trigger')
                    self._fds[key] = fd
                    self._psi_by_fd[fd] = (resource, scope, threshold, window)
                    if self._poller is not None:
                        self._poller.register(fd, select.POLLPRI | select.POLLERR | select.POLLHUP | select.POLLNVAL)
                except Exception:
                    self._psi_by_fd.pop(fd, None)
                    for registered_key, registered_fd in list(self._fds.items()):
                        if registered_fd == fd:
                            del self._fds[registered_key]
                    try:
                        os.close(fd)
                    except OSError:
                        # Preserve the original registration failure; never retry close.
                        pass
                    raise

    def _check_generation(self):
        try:
            fd = self.node.tree._directory(self.node._parts)
            try:
                st = os.fstat(fd)
                return (st.st_dev, st.st_ino) == self._generation
            finally:
                os.close(fd)
        except (IOError, OSError, ValueError):
            return False

    def poll(self, timeout=None):
        if self._closed:
            return None
        if self._pending:
            return self._pending.pop(0)
        if timeout is None:
            timeout = self.interval
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or
                math.isnan(timeout) or math.isinf(timeout) or timeout < 0):
            raise ValueError('timeout must be a non-negative number')
        timeout = min(float(timeout), self.interval)
        if self._v1:
            if timeout:
                time.sleep(timeout)
            try:
                stale = (getattr(self._vm, 'is_stale', lambda: False)() or
                         metrics._identity(self.node) != self._generation)
            except (IOError, OSError, ValueError):
                stale = True
            if stale:
                event = _event('removed', {'generation': self._generation})
                self.close()
                return event
            current = self._read_v1_state()
            try:
                stale = (metrics._identity(self.node) != self._generation or
                         getattr(self._vm, 'is_stale', lambda: False)())
            except (IOError, OSError, ValueError):
                stale = True
            if stale:
                event = _event('removed', {'generation': self._generation})
                self.close()
                return event
            changes = {}
            for key, value in current.items():
                previous = self._last.get(key)
                if previous != value:
                    changes[key] = {'previous': previous, 'value': value,
                                    'reset': (previous is not None and value < previous
                                              and key not in ('memory.under_oom', 'freezer.state'))}
            for key, previous in self._last.items():
                if key not in current:
                    changes[key] = {'previous': previous, 'value': None,
                                    'reset': False, 'availability': 'unavailable'}
            self._last = current
            freezer = dict((k, v) for k, v in changes.items() if k.startswith('freezer.'))
            memory = dict((k, v) for k, v in changes.items() if not k.startswith('freezer.'))
            if freezer:
                if memory:
                    self._pending.append(_event('memory', {'changes': memory}))
                return _event('lifecycle', {'changes': freezer})
            return _event('memory', {'changes': memory}) if memory else None
        ready = []
        if self._poller is not None and self._fds:
            try:
                ready = self._poller.poll(int(timeout * 1000))
            except (IOError, OSError, ValueError):
                if timeout:
                    time.sleep(timeout)
        elif timeout:
            time.sleep(timeout)
        if not self._check_generation():
            if not self._removed_reported:
                self._removed_reported = True
                event = _event('removed', {'generation': list(self._generation)})
                self.close()
                return event
            self.close()
            return None
        pressure = []
        bad_fd = False
        for fd, flags in ready:
            if flags & (getattr(select, 'POLLERR', 0) | getattr(select, 'POLLHUP', 0) | getattr(select, 'POLLNVAL', 0)):
                if fd in self._psi_by_fd:
                    bad_fd = True
                continue
            trigger = self._psi_by_fd.get(fd)
            if trigger is not None and flags & getattr(select, 'POLLPRI', 0):
                resource, scope, threshold, window = trigger
                pressure.append(_event('pressure', {'resource': resource, 'scope': scope,
                    'threshold_usec': threshold, 'window_usec': window}))
        if bad_fd:
            # A broken PSI descriptor must not create a readiness spin loop.
            broken = set(item[0] for item in ready if item[0] in self._psi_by_fd and
                item[1] & (getattr(select, 'POLLERR', 0) | getattr(select, 'POLLHUP', 0) | getattr(select, 'POLLNVAL', 0)))
            for fd in broken:
                try:
                    self._poller.unregister(fd)
                except (IOError, OSError, ValueError, KeyError):
                    # An invalidated descriptor may already be absent from the poll set.
                    pass
                self._psi_by_fd.pop(fd, None)
                for key, value in list(self._fds.items()):
                    if value == fd:
                        del self._fds[key]
                try:
                    os.close(fd)
                except OSError:
                    # The kernel has already reported this trigger descriptor as broken.
                    pass
        current = self._read_state()
        changes = {}
        for key, value in current.items():
            previous = self._last.get(key)
            if previous is None or previous != value:
                changes[key] = {'previous': previous, 'value': value, 'reset': previous is not None and value < previous}
        self._last = current
        if changes:
            if any(k.startswith('cgroup.events:') for k in changes):
                lifecycle = dict((k, v) for k, v in changes.items() if k.startswith('cgroup.events:'))
                self._pending.append(_event('lifecycle', {'changes': lifecycle, 'state': dict((k.split(':', 1)[1], v) for k, v in current.items() if k.startswith('cgroup.events:'))}))
            memory = dict((k, v) for k, v in changes.items() if k.startswith('memory.events'))
            if memory:
                self._pending.append(_event('memory', {'changes': memory}))
        self._pending.extend(pressure)
        return self._pending.pop(0) if self._pending else None

    def __iter__(self):
        return self

    def __next__(self):
        while not self._closed:
            event = self.poll()
            if event is not None:
                return event
        raise StopIteration

    next = __next__

    def close(self):
        if self._closed:
            return
        self._closed = True
        owned = list(self._fds.values())
        self._fds.clear()
        self._psi_by_fd.clear()
        if self._dirfd is not None:
            owned.append(self._dirfd)
            self._dirfd = None
        failure = None
        for fd in owned:
            try:
                os.close(fd)
            except OSError as exc:
                # Release every remaining handle before reporting the first failure.
                if exc.errno != errno.EBADF and failure is None:
                    failure = exc
        if failure is not None:
            raise failure

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def watch_v1(vm, timeout=1.0):
    """Opt in to bounded read-only sampling of native v1 memory events."""
    return Watcher(vm, timeout=timeout, v1_poll=True)


def watch(vm_or_node, timeout=1.0, psi=None):
    """Create a v2 watcher; PSI writes require explicit delegated ownership.

    ``timeout`` bounds the fallback polling cadence and every ``poll`` wait.
    """
    return Watcher(vm_or_node, timeout=timeout, psi=psi)
