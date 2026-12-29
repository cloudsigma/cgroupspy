"""Offline fail-closed tests for workload runner guards and scope ownership."""
import os
import runpy
import unittest


_MODULE = runpy.run_path(os.path.join(os.path.dirname(__file__), 'workload_qemu.py'))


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


if __name__ == '__main__':
    unittest.main()
