"""Monitoring must fail visibly while retaining valid rows and requested cadence."""
import json
import unittest

import mock

from cgroupspy import cli


class TopReliability(unittest.TestCase):
    def setUp(self):
        context = mock.MagicMock()
        self.inv = context.__enter__.return_value
        guest = mock.Mock(raw_path='/guest')
        guest.name = 'guest'
        self.inv.vms = [guest]
        self.out, self.err = mock.Mock(), mock.Mock()
        self.good = mock.Mock()
        self.good.delta.return_value = {'generation_stable': True, 'cpu_cores': 1.5}
        for name, value in [('_inventory', mock.Mock(return_value=context)),
                            ('metrics.snapshot', mock.Mock(return_value=self.good)),
                            ('time.sleep', mock.Mock())]:
            patcher = mock.patch('cgroupspy.cli.' + name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_partial_is_visible_without_polluting_json(self):
        self.inv.vms.append(self.inv.vms[0])
        cli.metrics.snapshot.side_effect = [self.good, RuntimeError('gone'), self.good]
        self.assertEqual(cli.main(['top', '--json'], self.out, self.err), 0)
        self.assertEqual(len(json.loads(self.out.write.call_args[0][0])), 1)
        self.assertIn('skipped 1 of 2', self.err.write.call_args[0][0])

    def test_total_failure_and_empty_inventory_differ(self):
        cli.metrics.snapshot.side_effect = IOError('denied')
        self.assertEqual(cli.main(['top', '--json'], self.out, self.err), 2)
        self.assertFalse(self.out.write.called)
        self.inv.vms = []
        self.assertEqual(cli.main(['top', '--json'], self.out, self.err), 0)
        self.assertEqual(json.loads(self.out.write.call_args[0][0]), [])

    def test_repeat_accounts_for_sampling_and_refresh_failure(self):
        self.inv.refresh.side_effect = [None, IOError('no longer available')]
        with mock.patch('cgroupspy.cli.metrics._clock', side_effect=[10.0, 10.5, 12.0]):
            status = cli.main(['top', '--repeat', '2', '--interval', '0.5'], self.out, self.err)
        self.assertEqual(status, 2)
        self.assertIn('refresh failed', self.err.write.call_args[0][0])
        self.assertEqual(cli.time.sleep.call_args_list, [mock.call(0.5), mock.call(1.5), mock.call(0.5)])
