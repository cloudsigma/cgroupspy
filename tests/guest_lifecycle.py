"""Safety checks and identity-bound lifecycle operations for disposable guests.

Keep these helpers in an importable module so they retain their dependencies
when the standalone runner is loaded via runpy on legacy Python interpreters.
This module does not import libvirt, connect to a host or create a domain.
"""
import os
import time


class QualificationError(RuntimeError):
    pass


def _require_environment():
    if os.environ.get('CGROUPSPY_RUN_GUEST_QUALIFICATION') != '1':
        raise QualificationError('explicit opt-in missing; refusing libvirt access')
    if os.environ.get('CI') != 'true' or os.environ.get('GITHUB_ACTIONS') != 'true':
        raise QualificationError('must run only in the dedicated GitHub Actions job')
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        raise QualificationError('repository test must not run as root')
    if (not os.environ.get('RUNNER_TEMP') or
            os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'):
        raise QualificationError('not a GitHub-hosted runner')
    if (os.environ.get('GITHUB_REPOSITORY') != 'cloudsigma/cgroupspy' or
            os.environ.get('GITHUB_JOB') != 'guest' or
            os.environ.get('GITHUB_EVENT_NAME') != 'pull_request' or
            os.environ.get('RUNNER_OS') != 'Linux'):
        raise QualificationError('unexpected repository, runner or workflow context')


def _is_no_domain(exc, libvirt):
    code = getattr(exc, 'get_error_code', lambda: None)()
    return code == getattr(libvirt, 'VIR_ERR_NO_DOMAIN', object())


def _lookup(conn, libvirt, ident):
    try:
        return conn.lookupByUUIDString(ident)
    except libvirt.libvirtError as exc:
        if _is_no_domain(exc, libvirt):
            return None
        raise


def _wait(predicate, description, timeout=20):
    monotonic = getattr(time, 'monotonic', time.time)
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.25)
    raise QualificationError('timed out waiting for ' + description)


def _cleanup(conn, libvirt, ident, name):
    """Destroy only the verified transient; confirm UUID disappearance safely."""
    found = _lookup(conn, libvirt, ident)
    if found is None:
        return
    if found.UUIDString().lower() != ident.lower() or found.name() != name:
        raise QualificationError('refusing cleanup: domain ownership mismatch')
    if found.isPersistent():
        raise QualificationError('refusing cleanup: domain is persistent')
    found.destroy()
    # Do not call methods on `found` after destroy; only query by the expected UUID.
    _wait(lambda: _lookup(conn, libvirt, ident) is None,
          'exact transient UUID disappearance')
