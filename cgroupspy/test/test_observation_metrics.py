import os
import shutil
import tempfile
import unittest
try:
    import unittest.mock as mock
except ImportError:
    import mock

from cgroupspy.metrics import capabilities


class ObservationMetricsTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='cgroupspy-caps-')
        self.addCleanup(shutil.rmtree, self.root)
        self.vm = type('VM', (object,), {'version': 2, 'name': 'guest', 'uuid': None,
                                        'raw_path': '/', 'node': type('Node', (object,), {'full_path': self.root})()})()

    def put(self, name, data):
        with open(os.path.join(self.root, name), 'w') as stream:
            stream.write(data)

    def test_positive_and_unlimited_evidence(self):
        self.put('cpu.stat', 'usage_usec 12\n')
        self.put('cpu.max', 'max 100000\n')
        self.put('memory.current', '0\n')
        self.put('memory.max', 'max\n')
        self.put('memory.events', 'oom 0\noom_kill 0\n')
        self.put('cpu.pressure', 'some avg10=0.0 avg60=0.0 avg300=0.0 total=0\n')
        result = capabilities(self.vm)
        self.assertEqual(result['cpu_usage'], 'available')
        self.assertEqual(result['cpu_limit'], 'unlimited')
        self.assertEqual(result['memory_current'], 'available')
        self.assertEqual(result['memory_limit'], 'unlimited')
        self.assertEqual(result['memory_events'], 'available')
        self.assertEqual(result['pressure_cpu'], 'available')
        self.assertEqual(result['memory_failcnt'], 'unsupported')

    def test_missing_and_invalid_are_not_unsupported(self):
        result = capabilities(self.vm)
        self.assertEqual(result['cpu_usage'], 'unavailable')
        self.assertEqual(result['memory_current'], 'unavailable')
        self.put('cpu.stat', 'usage_usec nope\n')
        self.assertEqual(capabilities(self.vm)['cpu_usage'], 'invalid')

    def test_denied_is_distinct(self):
        import sys
        module = '__builtin__' if sys.version_info[0] == 2 else 'builtins'
        with mock.patch(module + '.open', side_effect=IOError(13, 'denied')):
            self.assertEqual(capabilities(self.vm)['cpu_usage'], 'denied')

    def test_v1_semantic_unsupported_and_stale(self):
        self.vm.version = 1
        self.vm.node = type('Node', (object,), {'full_path': self.root,
              'controllers': {b'memory': type('N', (object,), {'full_path': self.root})(),
                              b'cpuacct': type('N', (object,), {'full_path': self.root})(),
                              b'cpu': type('N', (object,), {'full_path': self.root})()}})()
        result = capabilities(self.vm)
        self.assertEqual(result['pressure_cpu'], 'unsupported')
        self.assertEqual(result['memory_failcnt'], 'unavailable')
        self.put('cpuacct.usage', '1')
        self.put('cpu.cfs_quota_us', '-1')
        self.put('memory.usage_in_bytes', '0')
        self.put('memory.limit_in_bytes', '-1')
        self.put('memory.oom_control', 'under_oom 0\n')
        self.assertEqual(capabilities(self.vm)['cpu_limit'], 'unlimited')
        self.vm.is_stale = lambda: True
        with self.assertRaises(RuntimeError):
            capabilities(self.vm)


if __name__ == '__main__':
    unittest.main()
