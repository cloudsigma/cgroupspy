import json
import os
import tempfile
import shutil
import io
from unittest import TestCase
try:
    from unittest import mock
except ImportError:
    import mock

from cgroupspy import cli
from cgroupspy.diagnostics import diagnose, analyse_contention


class Obj(object):
    pass


class DiagnosticCliTests(TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='diagnostics-')
        self.addCleanup(shutil.rmtree, self.root)
        self.vm = Obj()
        self.vm.version, self.vm.name, self.vm.uuid, self.vm.raw_path = 2, u'guest-\u03bb', None, '/guest'
        self.vm.node = Obj()
        self.vm.node.full_path = self.root
        self.vm.node.name = 'guest'
        self.vm.vcpus_by_id = {}
        self.vm.iothreads_by_id = {}

    def put(self, name, text):
        with open(os.path.join(self.root, name), 'w') as f:
            f.write(text)

    def test_report_and_sparse_controller_states(self):
        self.put('cpu.stat', 'usage_usec 1000000\nnr_periods 10\nnr_throttled 0\n')
        self.put('cpu.max', 'max 100000')
        self.put('memory.current', '0')
        self.put('memory.max', 'max')
        with mock.patch('cgroupspy.metrics._clock', side_effect=[10.0, 12.0]), mock.patch('cgroupspy.diagnostics.time.sleep'):
            report = diagnose(self.vm, 1)
        data = report.to_dict()
        json.dumps(data, ensure_ascii=True)
        self.assertIn('guest-', report.summary())
        self.assertIsNone(data['delta']['io_read_bytes_per_sec'])
        self.assertEqual(data['snapshot']['memory']['current_bytes'], 0)
        self.assertEqual(data['snapshot']['availability']['memory_max_bytes'], 'unlimited')

    def test_bad_intervals_and_contention_one_sleep(self):
        for value in (0, -1, float('inf'), True, 'nope', 61):
            self.assertRaises(ValueError, diagnose, self.vm, value)
        self.put('cpu.stat', 'usage_usec 1000000\n')
        with mock.patch('cgroupspy.metrics._clock', side_effect=[10.0, 10.0, 11.0, 11.0]), mock.patch('cgroupspy.diagnostics.time.sleep') as sleep:
            result = analyse_contention([self.vm, self.vm], 1)
        self.assertEqual(sleep.call_count, 1)
        json.dumps(result)
        self.assertIn('not evidence', result['findings'][0]['interpretation'])

    def test_cli_requires_identity_and_handles_ambiguity(self):
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(cli.main(['inspect'], out, err), 2)
        self.assertIn('--vm', err.getvalue())
        class Inventory(object):
            def get_vm_node(self, name):
                raise ValueError('Ambiguous VM identity')
        self.assertRaises(ValueError, cli._resolve, Inventory(), 'dup')

    def test_json_escapes_controls(self):
        value = cli._json({'name': 'guest\n\u03bb'})
        self.assertIn('\\n', value)
        self.assertIn('\\u03bb', value)

    def test_plain_report_is_readable_and_top_allows_no_selector(self):
        from cgroupspy.diagnostics import DiagnosticReport
        from cgroupspy.metrics import Snapshot
        before = Snapshot({'cpu': {}, 'memory': {'current_bytes': 0, 'max_bytes': None},
                           'pressure': {}, 'availability': {'memory_max_bytes': 'unlimited'}})
        after = Snapshot({'cpu': {}, 'memory': {'current_bytes': 2048, 'max_bytes': None},
                          'pressure': {}, 'availability': {'memory_max_bytes': 'unlimited'}})
        report = DiagnosticReport(self.vm, before, after, {'cpu_cores': 0.25,
                 'throttled_periods_pct': 2.0, 'memory_current_bytes': 2048,
                 'memory_max_bytes': None, 'io_read_bytes_per_sec': None,
                 'io_write_bytes_per_sec': None, 'oom_kills': 0})
        text = cli._human_report(report)
        self.assertIn('CPU: 0.250 cores', text)
        self.assertIn('Memory: 2.00 KiB / unlimited', text)
        self.assertNotIn('{', text)
