import shutil
import tempfile
from unittest import TestCase
try:
    from unittest import mock
except ImportError:
    import mock

from cgroupspy.diagnostics import analyse_contention, _window_starvation, _numa_report
from cgroupspy.metrics import Snapshot
from cgroupspy.topology import Topology


class VM(object):
    pass


class PressurePatternTests(TestCase):
    def vm(self):
        root = tempfile.mkdtemp(prefix='pressure-pattern-')
        self.addCleanup(shutil.rmtree, root)
        vm = VM()
        vm.version, vm.name, vm.uuid, vm.raw_path = 2, 'guest', None, root
        vm.node = VM(); vm.node.full_path = root; vm.node.name = 'guest'
        vm.vcpus_by_id = {}; vm.iothreads_by_id = {}
        return vm

    def test_starvation_requires_full_pressure_below_capacity_and_no_throttle(self):
        base = {'generation_stable': True, 'capacity_stable': True, 'interval_seconds': 1,
                'pressure_stall_deltas_usec': {'cpu': {'full': 200000}}, 'cpu_cores': .2,
                'cpu_entitlement_cores': 1,
                'counter_deltas': {'cpu_periods': 100, 'throttled_periods': 0}}
        self.assertTrue(_window_starvation(base))
        throttled = dict(base, counter_deltas={'cpu_periods': 100, 'throttled_periods': 1})
        self.assertFalse(_window_starvation(throttled))
        some_only = dict(base, pressure_stall_deltas_usec={'cpu': {'some': 200000}})
        self.assertIsNone(_window_starvation(some_only))
        reset = dict(base, generation_stable=False)
        self.assertIsNone(_window_starvation(reset))

    def test_repeated_starvation_detected_independently_of_quota_pressure(self):
        vm = self.vm()
        rows = []
        for t, usage, stall in ((1, 0, 0), (2, .2, .2), (3, .4, .4)):
            rows.append(Snapshot({'version': 2, 'name': 'guest', 'uuid': None, 'raw_path': vm.raw_path,
                'generation': {'path': vm.raw_path, 'device': 1, 'inode': 2}, 'timestamp_monotonic': t,
                'availability': {}, 'counters': {'cpu_usage_seconds': usage, 'cpu_periods': t * 100,
                    'throttled_periods': 0},
                'cpu': {'entitlement_cores': 1}, 'memory': {},
                'pressure': {'cpu': {'some': {'total': 0}, 'full': {'total': stall * 1000000}}},
                'io': {'devices': {}}, 'vcpus': {}}))
        with mock.patch('cgroupspy.diagnostics.snapshot', side_effect=rows), mock.patch('cgroupspy.diagnostics.time.sleep'):
            result = analyse_contention([vm], 1, 3)
        self.assertTrue(any(f['code'] == 'sustained_cpu_starvation_risk' for f in result['findings']))
        self.assertFalse(any(f['code'] == 'sustained_cpu_pressure_risk' for f in result['findings']))

    def test_disabled_reset_or_throttled_pressure_is_not_starvation(self):
        for mode in ('disabled', 'reset', 'throttled'):
            vm = self.vm()
            rows = []
            for t in (1, 2, 3):
                inode = 2 if mode != 'reset' or t == 1 else 3
                total = None if mode == 'disabled' else (0 if t == 1 or mode == 'reset' else (t - 1) * 200000)
                counters = {'cpu_usage_seconds': (t - 1) * .2, 'cpu_periods': t * 100,
                            'throttled_periods': (t - 1) if mode == 'throttled' else 0}
                rows.append(Snapshot({'version': 2, 'name': 'guest', 'uuid': None, 'raw_path': vm.raw_path,
                    'generation': {'path': vm.raw_path, 'device': 1, 'inode': inode}, 'timestamp_monotonic': t,
                    'availability': {}, 'counters': counters, 'cpu': {'entitlement_cores': 1}, 'memory': {},
                    'pressure': {'cpu': {'some': {'total': 0}, 'full': {'total': total}}},
                    'io': {'devices': {}}, 'vcpus': {}}))
            with mock.patch('cgroupspy.diagnostics.snapshot', side_effect=rows), mock.patch('cgroupspy.diagnostics.time.sleep'):
                result = analyse_contention([vm], 1, 3)
            self.assertFalse(any(f['code'] == 'sustained_cpu_starvation_risk' for f in result['findings']), mode)

    def test_numa_distribution_and_unknown_remote_fraction(self):
        vm = self.vm()
        vm.node.memory = VM(); vm.node.memory.numa_stat = {'anon': {'N0': 75, 'N1': 25}}
        topology = Topology('/not-present')
        topology.numa_nodes = {0: {'cpus': {0}}, 1: {'cpus': {1}}}
        report = VM(); report.uuid = None; report.raw_path = vm.raw_path; report.name = 'guest'
        row, _ = _numa_report(vm, report, topology, lambda r: r.name)
        self.assertEqual(row['largest_node_bytes'], 75)
        self.assertEqual(row['largest_node_share'], .75)
        self.assertIsNone(row['remote_fraction_from_cpu_nodes'])
        vm.node.memory.numa_stat = {'anon': {'N0': 0, 'N1': 0}}
        row, _ = _numa_report(vm, report, topology, lambda r: r.name)
        self.assertIsNone(row['largest_node_share'])
        self.assertIsNone(row['remote_fraction_from_cpu_nodes'])

    def test_unmapped_numa_node_suppresses_remote_fraction(self):
        vm = self.vm()
        vm.node.memory = VM(); vm.node.memory.numa_stat = {'anon': {'N0': 80, 'N2': 20}}
        topology = Topology('/not-present')
        topology.numa_nodes = {0: {'cpus': {0}}, 1: {'cpus': {1}}}
        topology._vm_masks = lambda unused: {'effective_cpus': {0}}
        report = VM(); report.uuid = None; report.raw_path = vm.raw_path; report.name = 'guest'
        row, _ = _numa_report(vm, report, topology, lambda r: r.name)
        self.assertIsNone(row['remote_fraction_from_cpu_nodes'])
