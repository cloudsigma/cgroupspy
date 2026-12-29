"""Offline fail-closed tests for workload runner guards and scope ownership."""
import os
import runpy
import unittest
import unittest.mock as mock


_MODULE = runpy.run_path(os.path.join(os.path.dirname(__file__), 'workload_qemu.py'))
_GLOBALS = _MODULE['cleanup_guest'].__globals__


class WorkloadSafetyTests(unittest.TestCase):
    def call_gate(self, values):
        prior = dict(os.environ)
        try:
            for key in ('CGROUPSPY_RUN_WORKLOAD_QUALIFICATION', 'CI', 'GITHUB_ACTIONS',
                        'RUNNER_ENVIRONMENT', 'RUNNER_OS', 'GITHUB_REPOSITORY',
                        'GITHUB_EVENT_NAME', 'GITHUB_JOB', 'RUNNER_TEMP'):
                os.environ.pop(key, None)
            os.environ.update(values)
            return _MODULE['require_gate']()
        finally:
            os.environ.clear()
            os.environ.update(prior)

    def test_missing_opt_in_refuses(self):
        with self.assertRaises(_MODULE['QualificationError']):
            self.call_gate({'CI': 'true', 'GITHUB_ACTIONS': 'true'})

    def test_self_hosted_refuses(self):
        with self.assertRaises(_MODULE['QualificationError']):
            self.call_gate({'CGROUPSPY_RUN_WORKLOAD_QUALIFICATION': '1', 'CI': 'true',
                            'GITHUB_ACTIONS': 'true', 'RUNNER_ENVIRONMENT': 'self-hosted',
                            'RUNNER_OS': 'Linux', 'GITHUB_REPOSITORY': 'cloudsigma/cgroupspy',
                            'GITHUB_EVENT_NAME': 'pull_request', 'GITHUB_JOB': 'workload',
                            'RUNNER_TEMP': '/tmp'})

    def test_wrong_repo_and_event_refuse(self):
        base = {'CGROUPSPY_RUN_WORKLOAD_QUALIFICATION': '1', 'CI': 'true',
                'GITHUB_ACTIONS': 'true', 'RUNNER_ENVIRONMENT': 'github-hosted',
                'RUNNER_OS': 'Linux', 'GITHUB_REPOSITORY': 'attacker/fork',
                'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_JOB': 'workload',
                'RUNNER_TEMP': '/tmp'}
        with self.assertRaises(_MODULE['QualificationError']):
            self.call_gate(base)

    def test_owned_scope_name_must_bind_current_pid_and_random_guest(self):
        owned = _MODULE['owned_unit']
        self.assertTrue(owned('machine-qemu-123-cgq0123456789.scope', 123))
        self.assertTrue(owned('machine-qemu-123-cgq0123456789dst.scope', 123))
        self.assertFalse(owned('machine-qemu-124-cgq0123456789.scope', 123))
        self.assertFalse(owned('machine-qemu-123-other.scope', 123))
        self.assertFalse(owned('machine-qemu-123-cgq0123456789.service', 123))

    def test_cleanup_reaches_exact_scope_fallback_after_owned_pid_survives_qmp(self):
        guest = {'unit': 'machine-qemu-123-cgq0123456789.scope', 'name': 'cgq0123456789',
                 'qmp': '/private/qmp', 'pid': mock.Mock()}
        guest['pid'].read_text.return_value = '456\n'
        stop = mock.Mock()
        with mock.patch.dict(_GLOBALS, {'verified_owner': lambda g, p: (g.update(owned_pid=456) or True),
                                      'qmp': mock.Mock(),
                                      'wait_for': mock.Mock(side_effect=[
                                          _MODULE['QualificationError']('still alive'), None]),
                                      'run_checked': stop}):
            _MODULE['cleanup_guest'](guest, 123, '/systemctl')
            stop.assert_called_once_with(
                ['sudo', '/systemctl', 'stop', guest['unit']], timeout=8)

    def test_cleanup_refuses_unproven_owner_without_stopping(self):
        guest = {'unit': 'machine-qemu-123-cgq0123456789.scope', 'name': 'cgq0123456789',
                 'qmp': '/private/qmp', 'pid': mock.Mock()}
        stop = mock.Mock()
        with mock.patch.dict(_GLOBALS, {'verified_owner': lambda g, p: False,
                                      'run_checked': stop}):
            with self.assertRaises(_MODULE['QualificationError']):
                _MODULE['cleanup_guest'](guest, 123, '/systemctl')
            stop.assert_not_called()

    def test_cleanup_accepts_exact_previously_proven_guest_after_pid_exit(self):
        guest = {'unit': 'machine-qemu-123-cgq0123456789.scope', 'name': 'cgq0123456789',
                 'qmp': '/private/qmp', 'pid': mock.Mock(), 'ownership_proven': True,
                 'owned_pid': 987654321}
        stop = mock.Mock()
        with mock.patch.dict(_GLOBALS, {'run_checked': stop}), \
                mock.patch.object(_GLOBALS['pathlib'].Path, 'exists', return_value=False):
            _MODULE['cleanup_guest'](guest, 123, '/systemctl')
            stop.assert_not_called()

    def test_cleanup_accepts_reaped_scope_after_exact_pid_exit(self):
        guest = {'unit': 'machine-qemu-123-cgq0123456789.scope', 'name': 'cgq0123456789',
                 'qmp': '/private/qmp', 'pid': mock.Mock(), 'owned_pid': 456}
        stop = mock.Mock(side_effect=__import__('subprocess').CalledProcessError(5, ['systemctl', 'stop']))
        patch_state = mock.patch.dict(_GLOBALS, {'verified_owner': lambda g, p: (g.update(owned_pid=456) or True),
                                                   'qmp': mock.Mock(),
                                                   'wait_for': mock.Mock(side_effect=[
                                                       _MODULE['QualificationError']('still alive')]),
                                                   'run_checked': stop})
        patch_exists = mock.patch.object(_GLOBALS['pathlib'].Path, 'exists', return_value=False)
        with patch_state:
            with patch_exists:
                _MODULE['cleanup_guest'](guest, 123, '/systemctl')
        stop.assert_called_once()

    def test_shared_windows_require_three_complete_valid_guest_windows(self):
        validate = _MODULE['validate_shared_windows']
        valid = {'generation_stable': True, 'interval_seconds': .6, 'cpu_cores': .02}
        validate([[dict(valid), dict(valid)] for _ in range(3)], ['a', 'b'])
        for windows in (
                [[dict(valid), dict(valid)] for _ in range(2)],
                [[dict(valid)] for _ in range(3)],
                [[dict(valid), {'generation_stable': False, 'interval_seconds': .6,
                                'cpu_cores': .02}] for _ in range(3)],
                [[dict(valid), {'generation_stable': True, 'interval_seconds': None,
                                'cpu_cores': .02}] for _ in range(3)]):
            with self.assertRaises(_MODULE['QualificationError']):
                validate(windows, ['a', 'b'])

    def test_migration_requires_valid_local_deltas_and_rejects_cross_generation(self):
        class Snapshot:
            def __init__(self, delta, generation):
                self.result, self.generation = delta, generation
            def delta(self, before):
                return self.result
            def to_dict(self):
                return {'generation': self.generation, 'version': 2, 'uuid': None}
        stable_idle = {'generation_stable': True, 'cpu_cores': .0}
        stable_busy = {'generation_stable': True, 'cpu_cores': .1}
        src_before = Snapshot(None, '/machine.slice/source')
        src_after = Snapshot(stable_idle, '/machine.slice/source')
        dst_before = Snapshot(None, '/machine.slice/dest')
        dst_after = Snapshot(stable_busy, '/machine.slice/dest')
        dst_after.delta = lambda before: ({'generation_stable': False} if before is src_before else stable_busy)
        src_delta, dst_delta = _MODULE['validate_migration_deltas'](
            src_before, src_after, dst_before, dst_after)
        self.assertEqual(src_delta, stable_idle)
        self.assertEqual(dst_delta, stable_busy)
        dst_after.delta = lambda before: stable_busy
        with self.assertRaisesRegex(_MODULE['QualificationError'], 'cross-generation'):
            _MODULE['validate_migration_deltas'](src_before, src_after, dst_before, dst_after)
        dst_after.generation = src_before.generation
        with self.assertRaisesRegex(_MODULE['QualificationError'], 'distinct source/destination'):
            _MODULE['validate_migration_deltas'](src_before, src_after, dst_before, dst_after)

    def test_cleanup_propagates_fallback_error_after_attempt(self):
        guest = {'unit': 'machine-qemu-123-cgq0123456789.scope', 'name': 'cgq0123456789',
                 'qmp': '/private/qmp', 'pid': mock.Mock(), 'owned_pid': 456}
        stop_error = RuntimeError('systemctl stop failed')
        with mock.patch.dict(_GLOBALS, {'verified_owner': lambda g, p: (g.update(owned_pid=456) or True),
                                      'qmp': mock.Mock(),
                                      'wait_for': mock.Mock(side_effect=[
                                          _MODULE['QualificationError']('still alive')]),
                                      'run_checked': mock.Mock(side_effect=stop_error)}):
            with self.assertRaisesRegex(RuntimeError, 'systemctl stop failed'):
                _MODULE['cleanup_guest'](guest, 123, '/systemctl')


if __name__ == '__main__':
    unittest.main()
