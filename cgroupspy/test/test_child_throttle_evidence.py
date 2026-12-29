from unittest import TestCase
try:
    from unittest import mock
except ImportError:
    import mock

from cgroupspy.diagnostics import analyse_contention
from cgroupspy.metrics import Snapshot
from cgroupspy.topology import Topology


class ChildThrottleEvidenceTests(TestCase):
    def sample(self, version, stamp, child_counters, child_ids=None, inode=2, full=None):
        if child_ids is None:
            child_ids = tuple((child_counters or {}).keys())
        vcpus = {}
        for index in child_ids:
            counters = (child_counters or {}).get(index)
            vcpus[index] = {
                'usage': None if counters is None else counters[0],
                'unit': 'usec' if version == 2 else 'ns',
                'generation': {'path': '/guest/vcpu' + index, 'device': 1,
                               'inode': inode},
                'availability': 'available' if counters is not None else 'unavailable',
                'usage_seconds': None, 'quota_us': None, 'period_us': None,
                'entitlement_cores': None, 'entitlement_status': 'unavailable',
                'periods': None if counters is None else counters[1],
                'throttled_periods': None if counters is None else counters[2]}
        return Snapshot({
            'version': version, 'name': 'guest', 'uuid': None, 'raw_path': '/guest',
            'generation': {'path': '/guest', 'device': 1, 'inode': 2},
            'timestamp_monotonic': stamp, 'availability': {},
            'counters': {'cpu_usage_seconds': stamp * .2, 'cpu_periods': stamp * 100,
                         'throttled_periods': 0},
            'cpu': {'entitlement_cores': 1}, 'memory': {},
            'pressure': {'cpu': {'some': {'total': (full or 0) * 1000000},
                                 'full': {'total': (full or 0) * 1000000}}},
            'io': {'devices': {}}, 'vcpus': vcpus})

    def test_zero_is_proven_for_v1_and_v2(self):
        for version in (1, 2):
            before = self.sample(version, 1, {'0': (10, 100, 0)})
            after = self.sample(version, 2, {'0': (20, 110, 0)})
            self.assertEqual(after.delta(before)['vcpu_throttled_periods_pct'], {'0': 0.0})

    def test_unknown_or_changed_child_evidence_is_not_zero(self):
        for version in (1, 2):
            before = self.sample(version, 1, {'0': (10, 100, 0)})
            missing = self.sample(version, 2, {'0': None})
            self.assertIsNone(missing.delta(before)['vcpu_throttled_periods_pct']['0'])
            added = self.sample(version, 2, {'0': (20, 110, 0), '1': (20, 110, 0)})
            self.assertIsNone(added.delta(before)['vcpu_throttled_periods_pct']['1'])
            removed = self.sample(version, 2, {}, child_ids=())
            self.assertIsNone(removed.delta(before)['vcpu_throttled_periods_pct']['0'])
            replaced = self.sample(version, 2, {'0': (20, 110, 0)}, inode=3)
            self.assertIsNone(replaced.delta(before)['vcpu_throttled_periods_pct']['0'])

    def test_positive_child_percentage_is_preserved(self):
        before = self.sample(2, 1, {'0': (10, 100, 5)})
        after = self.sample(2, 2, {'0': (20, 110, 10)})
        self.assertEqual(after.delta(before)['vcpu_throttled_periods_pct'], {'0': 50.0})

    def test_bad_child_rate_bounds_invalidate_only_child_evidence(self):
        before = self.sample(2, 1, {'0': (10, 100, 1)})
        after = self.sample(2, 2, {'0': (20, 110, 12)})
        delta = after.delta(before)
        self.assertEqual(delta['throttled_periods_pct'], 0.0)
        self.assertEqual(delta['vcpu_throttled_periods_pct'], {'0': None})

    def _contention(self, children):
        class VM(object):
            version, name, uuid, raw_path = 2, 'guest', None, '/guest'
            node = type('Node', (object,), {'full_path': '/guest'})()
            vcpus_by_id, iothreads_by_id = {0: object()}, {}

        rows = [self.sample(2, i + 1, {'0': counters}, full=i * .2)
                for i, counters in enumerate(children)]
        topology = Topology('/not-present')
        with mock.patch('cgroupspy.diagnostics.snapshot', side_effect=rows), \
                mock.patch('cgroupspy.diagnostics.Topology.discover', return_value=topology), \
                mock.patch('cgroupspy.diagnostics.time.sleep'):
            return analyse_contention([VM()], 1, 3)

    def test_zero_throttled_periods_allow_starvation_signal(self):
        result = self._contention([(10, 100, 5), (20, 110, 5), (30, 120, 5)])
        self.assertIn('sustained_cpu_starvation_risk',
                      [item['code'] for item in result['findings']])

    def test_missing_middle_child_stats_preserve_full_interval_throttle(self):
        result = self._contention([(10, 100, 5), None, (30, 120, 15)])
        report = result['reports'][0]
        self.assertEqual(report['delta']['vcpu_throttled_periods_pct'], {'0': 50.0})
        codes = [finding['code'] for finding in result['findings']]
        self.assertIn('observed_throttling', codes)
        self.assertNotIn('sustained_cpu_starvation_risk', codes)
        self.assertEqual(result['sustained'][0]['starvation_status'], 'unknown')
