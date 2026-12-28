"""Offline safety tests for the opt-in guest gate; never import libvirt."""
from __future__ import absolute_import

import os
import runpy
import unittest


_SCRIPT = os.path.join(os.path.dirname(__file__), 'integration_guest.py')
_MODULE = runpy.run_path(_SCRIPT)


class _LibvirtError(Exception):
    def __init__(self, code):
        Exception.__init__(self, code)
        self.code = code
    def get_error_code(self):
        return self.code


class _Libvirt(object):
    libvirtError = _LibvirtError
    VIR_ERR_NO_DOMAIN = 42


class _Domain(object):
    def __init__(self, name, ident, persistent=False):
        self._name, self._id = name, ident
        self.persistent = persistent
        self.destroyed = False
    def name(self): return self._name
    def UUIDString(self): return self._id
    def isPersistent(self): return self.persistent
    def destroy(self):
        self.destroyed = True


class _Connection(object):
    def __init__(self, domain=None, failures=None, lookup_result=None):
        self.domain = domain
        self.failures = list(failures or [])
        self.lookup_result = lookup_result
        self.lookups = 0
    def lookupByUUIDString(self, ident):
        self.lookups += 1
        if self.failures:
            raise self.failures.pop(0)
        if self.lookup_result is not None:
            return self.lookup_result
        if self.domain is None or self.domain.UUIDString().lower() != ident.lower():
            raise _LibvirtError(_Libvirt.VIR_ERR_NO_DOMAIN)
        # Mimic libvirt state after destroy: lookup by UUID returns no-domain.
        if self.domain.destroyed:
            return self._vanish()
        return self.domain
    def _vanish(self):
        self.domain = None
        raise _LibvirtError(_Libvirt.VIR_ERR_NO_DOMAIN)


class GuestSafetyTests(unittest.TestCase):
    def _env(self, values):
        prior = dict(os.environ)
        try:
            for key in ('CGROUPSPY_RUN_GUEST_QUALIFICATION', 'CI', 'GITHUB_ACTIONS', 'RUNNER_TEMP'):
                os.environ.pop(key, None)
            os.environ.update(values)
            return _MODULE['_require_environment']()
        finally:
            os.environ.clear()
            os.environ.update(prior)

    def test_missing_opt_in_refuses_before_libvirt(self):
        with self.assertRaises(_MODULE['QualificationError']):
            self._env({'CI': 'true', 'GITHUB_ACTIONS': 'true', 'RUNNER_TEMP': '/tmp'})

    def test_non_ci_and_missing_runner_temp_refuse(self):
        with self.assertRaises(_MODULE['QualificationError']):
            self._env({'CGROUPSPY_RUN_GUEST_QUALIFICATION': '1', 'CI': 'true',
                       'GITHUB_ACTIONS': 'true', 'RUNNER_TEMP': '/tmp'})

    def test_non_hosted_runner_refuses(self):
        with self.assertRaises(_MODULE['QualificationError']):
            self._env({'CGROUPSPY_RUN_GUEST_QUALIFICATION': '1', 'CI': 'true',
                       'GITHUB_ACTIONS': 'true', 'RUNNER_TEMP': '/tmp',
                       'RUNNER_ENVIRONMENT': 'self-hosted'})

    def test_cleanup_destroys_only_matching_transient_and_confirms_absence(self):
        domain = _Domain('guest', 'abc')
        conn = _Connection(domain)
        _MODULE['_cleanup'](conn, _Libvirt, 'abc', 'guest')
        self.assertTrue(domain.destroyed)
        self.assertIsNone(conn.domain)
        self.assertGreaterEqual(conn.lookups, 2)

    def test_cleanup_refuses_persistent_domain_without_destroying(self):
        domain = _Domain('guest', 'abc', persistent=True)
        with self.assertRaises(_MODULE['QualificationError']):
            _MODULE['_cleanup'](_Connection(domain), _Libvirt, 'abc', 'guest')
        self.assertFalse(domain.destroyed)

    def test_cleanup_refuses_mismatched_owner_without_destroying(self):
        domain = _Domain('other', 'abc')
        with self.assertRaises(_MODULE['QualificationError']):
            _MODULE['_cleanup'](_Connection(domain), _Libvirt, 'abc', 'guest')
        self.assertFalse(domain.destroyed)

    def test_cleanup_treats_only_no_domain_as_absence(self):
        conn = _Connection(failures=[_LibvirtError(9)])
        with self.assertRaises(_LibvirtError):
            _MODULE['_cleanup'](conn, _Libvirt, 'abc', 'guest')

    def test_cleanup_accepts_genuine_absence(self):
        _MODULE['_cleanup'](_Connection(), _Libvirt, 'abc', 'guest')

    def test_cleanup_refuses_uuid_identity_race_without_destroying(self):
        domain = _Domain('guest', 'different-uuid')
        with self.assertRaises(_MODULE['QualificationError']):
            _MODULE['_cleanup'](_Connection(lookup_result=domain),
                                _Libvirt, 'abc', 'guest')
        self.assertFalse(domain.destroyed)


if __name__ == '__main__':
    unittest.main()
