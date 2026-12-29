"""Repeatable synthetic cgroup-v2 VM inventory and sampling benchmark.

This uses ordinary temporary files only; it never accesses or changes host
cgroups. See docs/benchmarks.md for interpretation and limitations.
"""
from __future__ import print_function

import argparse
import json
import os
import resource
import tempfile
import time

from cgroupspy.vm import VMTree


def _clock():
    fn = getattr(time, 'perf_counter', None) or getattr(time, 'monotonic', None)
    return fn() if fn else time.time()


def _write(path, value):
    with open(path, 'w') as stream:
        stream.write(value)


def _fixture(root, count):
    _write(os.path.join(root, 'cgroup.controllers'), 'cpu io memory cpuset')
    parent = os.path.join(root, 'machine.slice')
    os.mkdir(parent)
    guest_dirs = []
    for i in range(count):
        # systemd-style escaped hyphens exercise real discovery parsing.
        guest = os.path.join(parent, 'machine-qemu\\x2d%d\\x2dguest%d.scope' % (i + 1, i))
        os.mkdir(guest)
        group = os.path.join(guest, 'libvirt')
        os.mkdir(group)
        _write(os.path.join(guest, 'cpu.stat'),
               'usage_usec 100000\nnr_periods 10\nnr_throttled 1\nthrottled_usec 1000\n')
        _write(os.path.join(guest, 'cpu.max'), '400000 100000')
        _write(os.path.join(guest, 'memory.current'), '1073741824')
        _write(os.path.join(guest, 'memory.max'), '2147483648')
        _write(os.path.join(guest, 'memory.events'), 'oom_kill 0\n')
        _write(os.path.join(guest, 'io.stat'), '8:0 rbytes=45000 wbytes=20000 rios=40 wios=5\n')
        for label in ('vcpu0', 'vcpu1', 'vcpu2', 'vcpu3', 'iothread1', 'emulator'):
            child = os.path.join(group, label)
            os.mkdir(child)
            _write(os.path.join(child, 'cpu.stat'), 'usage_usec 25000\n')
        guest_dirs.append(guest)
    return guest_dirs


def _fd_count():
    try:
        return len(os.listdir('/proc/self/fd'))
    except (IOError, OSError):
        return None


def _one_run(count):
    # TemporaryDirectory removes the entire synthetic tree on success or error.
    with tempfile.TemporaryDirectory(prefix='cgroupspy-vm-scale-') as root:
        guest_dirs = _fixture(root, count)
        fd_before = _fd_count()
        start = _clock()
        inventory = VMTree.discover(root, version=2)
        discovered = _clock()
        try:
            vms = inventory.vms
            assert len(vms) == count, 'discovery count mismatch'
            assert all(len(vm.vcpus_by_id) == 4 and
                       len(vm.iothreads_by_id) == 1 and vm.emulator is not None
                       for vm in vms), 'thread-group counts mismatch'
            assert all(vm.version == 2 for vm in vms), 'unexpected hierarchy version'

            snapshots = [vm.snapshot() for vm in vms]
            sampled = _clock()
            assert len(snapshots) == count
            assert all(s.to_dict()['memory']['current_bytes'] == 1073741824
                       for s in snapshots), 'memory usage validation failed'
            assert all(s.to_dict()['cpu']['usage_native'] == 100000
                       for s in snapshots), 'CPU usage validation failed'

            # Advance counters by known amounts before timing the second round.
            for guest in guest_dirs:
                _write(os.path.join(guest, 'cpu.stat'),
                       'usage_usec 200000\nnr_periods 20\nnr_throttled 3\nthrottled_usec 3000\n')
                _write(os.path.join(guest, 'io.stat'),
                       '8:0 rbytes=55000 wbytes=25000 rios=50 wios=7\n')
            repeat_start = _clock()
            after = [vm.snapshot() for vm in vms]
            deltas = [new.delta(old) for new, old in zip(after, snapshots)]
            repeated = _clock()
            positive = sum(1 for delta in deltas
                           if delta.get('cpu_cores') is not None and delta['cpu_cores'] > 0)
            assert positive == count, 'expected positive CPU delta for every guest'
            assert all(delta.get('generation_stable') for delta in deltas), 'unstable generation'
            assert all(delta.get('io_read_bytes_per_sec') is not None and
                       delta['io_read_bytes_per_sec'] > 0 for delta in deltas), 'I/O delta missing'

            refresh_start = _clock()
            inventory.refresh()
            refreshed = _clock()
            assert len(inventory.vms) == count, 'refresh count mismatch'
        finally:
            inventory.close()

        fd_after = _fd_count()
        fd_change = (fd_after - fd_before if fd_before is not None and
                     fd_after is not None else None)
        assert fd_change in (None, 0), 'file descriptor leak: {}'.format(fd_change)
        peak_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return {
            'guests': count,
            'vcpus_per_guest': 4,
            'io_threads_per_guest': 1,
            'emulators_per_guest': 1,
            'discovery_ms': round((discovered - start) * 1000.0, 3),
            'full_snapshot_ms': round((sampled - discovered) * 1000.0, 3),
            'repeat_snapshot_and_delta_ms': round((repeated - repeat_start) * 1000.0, 3),
            'refresh_ms': round((refreshed - refresh_start) * 1000.0, 3),
            'positive_cpu_deltas': positive,
            'fd_net_change': fd_change,
            'process_peak_rss_kib': peak_kib,
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sizes', nargs='+', type=int, default=[100, 500, 1000],
                        help='positive synthetic guest counts (default: 100 500 1000)')
    parser.add_argument('--json', action='store_true', help='emit machine-readable JSON')
    args = parser.parse_args(argv)
    if not args.sizes or any(size <= 0 for size in args.sizes):
        parser.error('sizes must be positive integers')
    results = [_one_run(size) for size in args.sizes]
    output = {'benchmark': 'cgroupspy synthetic v2 VM scale',
              'fixture': 'temporary ordinary files; no kernel cgroup access',
              'results': results}
    if args.json:
        print(json.dumps(output, sort_keys=True, indent=2))
    else:
        for row in results:
            print('guests={guests} discovery={discovery_ms}ms snapshot={full_snapshot_ms}ms '
                  'repeat+delta={repeat_snapshot_and_delta_ms}ms refresh={refresh_ms}ms '
                  'rss_peak={process_peak_rss_kib}KiB fds={fd_net_change}'.format(**row))
    return 0


if __name__ == '__main__':
    main()
