import json
import io
import os
import tempfile
import shutil
from unittest import TestCase
try:
    from unittest import mock
except ImportError:
    import mock

from cgroupspy import cli
from cgroupspy.diagnostics import analyse_contention
from cgroupspy.metrics import Snapshot


class VM(object):
    pass


class SustainedDiagnosticsTests(TestCase):
    def vm(self):
        root = tempfile.mkdtemp(prefix='sustained-')
        self.addCleanup(shutil.rmtree, root)
        vm = VM()
        vm.version, vm.name, vm.uuid, vm.raw_path = 2, 'guest', None, root
        vm.node = VM(); vm.node.full_path = root; vm.node.name = 'guest'
        vm.vcpus_by_id = {}; vm.iothreads_by_id = {}
        return vm

    def test_sustained_requires_repeated_pressure_and_entitlement(self):
        vm = self.vm()
        data = []
        for t, usage, stall in ((1, 0, 0), (2, 900000, 500000), (3, 1800000, 1000000), (4, 2700000, 1500000)):
            data.append(Snapshot({'version': 2, 'name': 'guest', 'uuid': None, 'raw_path': vm.raw_path,
                'generation': {'path': vm.raw_path, 'device': 1, 'inode': 2}, 'timestamp_monotonic': t,
                'availability': {}, 'counters': {'cpu_usage_seconds': usage / 1000000.0},
                'cpu': {'entitlement_cores': 1}, 'memory': {}, 'pressure': {'cpu': {'some': {'total': stall}}},
                'io': {'devices': {}}, 'vcpus': {}}))
        with mock.patch('cgroupspy.diagnostics.snapshot', side_effect=data), mock.patch('cgroupspy.diagnostics.time.sleep'):
            result = analyse_contention([vm], 1, 4)
        self.assertEqual(result['sustained'][0]['status'], 'sustained_pressure_and_demand_observed')
        self.assertTrue(any(f['code'] == 'sustained_cpu_pressure_risk' for f in result['findings']))
        json.dumps(result)

    def test_disjoint_pressure_and_demand_windows_do_not_qualify(self):
        from cgroupspy.diagnostics import _window_pressure
        self.assertFalse(_window_pressure({'generation_stable': True, 'interval_seconds': 1,
            'pressure_stall_deltas_usec': {'cpu': {'some': 1}}, 'cpu_cores': 1,
            'cpu_entitlement_cores': 1}))
        self.assertFalse(_window_pressure({'generation_stable': True, 'interval_seconds': 1,
            'pressure_stall_deltas_usec': {'cpu': {'some': 500000}}, 'cpu_cores': .1,
            'cpu_entitlement_cores': 1}))
        self.assertIsNone(_window_pressure({'generation_stable': False, 'interval_seconds': 1,
            'pressure_stall_deltas_usec': {'cpu': {'some': 500000}}, 'cpu_cores': 1,
            'cpu_entitlement_cores': 1}))

    def test_numa_zero_and_missing_cpu_evidence_are_not_remote(self):
        from cgroupspy.diagnostics import _numa_report
        from cgroupspy.topology import Topology
        vm = self.vm()
        vm.node.memory = VM(); vm.node.memory.numa_stat = {'anon': {'N0': 100, 'N1': 0}}
        topology = Topology('/not-present')
        topology.numa_nodes = {0: {'cpus': set([0])}, 1: {'cpus': set([1])}}
        report = VM(); report.uuid = None; report.raw_path = vm.raw_path; report.name = vm.name
        row, misplaced = _numa_report(vm, report, topology, lambda r: r.name)
        self.assertFalse(misplaced)
        self.assertEqual(row['total_bytes'], 100)
        self.assertIsNone(row['remote_bytes_from_cpu_nodes'])

    def test_invalid_windows_unknown_and_sample_bound(self):
        vm = self.vm()
        def sample(t, ino):
            return Snapshot({'version': 2, 'name': 'guest', 'uuid': None, 'raw_path': vm.raw_path,
                'generation': {'path': vm.raw_path, 'device': 1, 'inode': ino}, 'timestamp_monotonic': t,
                'availability': {}, 'counters': {}, 'cpu': {'entitlement_cores': None}, 'memory': {},
                'pressure': {'cpu': None}, 'io': {'devices': {}}, 'vcpus': {}})
        with mock.patch('cgroupspy.diagnostics.snapshot', side_effect=[sample(1, 2), sample(2, 3), sample(3, 3)]), mock.patch('cgroupspy.diagnostics.time.sleep'):
            result = analyse_contention([vm], 1, 3)
        self.assertEqual(result['sustained'][0]['status'], 'unknown')
        for count in (0, 11, True):
            self.assertRaises(ValueError, analyse_contention, [vm], 1, count)

    def test_counter_reversal_marks_sustained_unknown(self):
        vm = self.vm()
        def sample(t, usage, stall):
            return Snapshot({'version': 2, 'name': 'guest', 'uuid': None, 'raw_path': vm.raw_path,
                'generation': {'path': vm.raw_path, 'device': 1, 'inode': 2}, 'timestamp_monotonic': t,
                'availability': {}, 'counters': {'cpu_usage_seconds': usage},
                'cpu': {'entitlement_cores': 1}, 'memory': {},
                'pressure': {'cpu': {'some': {'total': stall}}}, 'io': {'devices': {}}, 'vcpus': {}})
        with mock.patch('cgroupspy.diagnostics.snapshot', side_effect=[sample(1, 1, 100), sample(2, 0, 0), sample(3, 1, 100)]), mock.patch('cgroupspy.diagnostics.time.sleep'):
            result = analyse_contention([vm], 1, 3)
        self.assertEqual(result['sustained'][0]['status'], 'unknown')

    def test_quota_change_before_first_window_does_not_qualify(self):
        vm = self.vm()
        data = []
        for t, quota, usage, stall in ((1, 2, 0, 0), (2, 1, .9, .5), (3, 1, 1.8, 1.0)):
            data.append(Snapshot({'version': 2, 'name': 'guest', 'uuid': None, 'raw_path': vm.raw_path,
                'generation': {'path': vm.raw_path, 'device': 1, 'inode': 2}, 'timestamp_monotonic': t,
                'availability': {}, 'counters': {'cpu_usage_seconds': usage},
                'cpu': {'entitlement_cores': quota}, 'memory': {},
                'pressure': {'cpu': {'some': {'total': stall * 1000000}}}, 'io': {'devices': {}}, 'vcpus': {}}))
        with mock.patch('cgroupspy.diagnostics.snapshot', side_effect=data), mock.patch('cgroupspy.diagnostics.time.sleep'):
            result = analyse_contention([vm], 1, 3)
        self.assertNotEqual(result['sustained'][0]['status'], 'sustained_pressure_and_demand_observed')

    def test_cli_flag_is_limited_to_contention(self):
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(cli.main(['inspect', '--vm', 'guest', '--samples', '3'], out, err), 2)
        self.assertIn('--samples is only valid', err.getvalue())
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(cli.main(['list', '--samples', '1'], out, err), 2)
        self.assertIn('--samples is only valid', err.getvalue())
