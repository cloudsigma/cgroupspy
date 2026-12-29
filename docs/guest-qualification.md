# Disposable libvirt/QEMU guest qualification

This is a separate, opt-in acceptance gate; it does not change the pinned release CI or
`tests/integration_linux.py`. GitHub Actions runs it on Ubuntu 22.04 and 24.04 only for
trusted, same-repository, non-draft development pull requests. It uses runner-packaged
QEMU/libvirt and Python bindings, a read-only repository token, no secrets, and no
persisted checkout credentials. Fork pull requests are deliberately excluded.

The test fails closed unless `CGROUPSPY_RUN_GUEST_QUALIFICATION=1`, GitHub Actions CI,
`RUNNER_TEMP`, and `RUNNER_ENVIRONMENT=github-hosted` are present and the Python process
is unprivileged. It also checks the Linux runner, exact repository, PR event and
`guest` job name. It refuses to run if any guest domain is already present. It opens the local system libvirt API, generates
a short unpredictable name and UUID, and creates a transient domain with 128 MiB RAM,
two vCPUs, no disk or network, and paused startup.
Paused startup prevents an OS-less guest from boot-looping. QEMU's software TCG backend
is checked by the workflow. The script uses `VMTree.discover(..., libvirt_lookup=True)`
with the production read-only resolver and searches only `machine.slice`. It checks real
name/UUID/cgroup and vCPU indexing, samples and takes a timed metrics delta, then
refreshes the still-open inventory after exact-identity cleanup. Failure to observe a
real matching guest is a hard failure, never a skip.

Before creating anything, the test refuses if any guest domain already exists. Cleanup
is restricted to the generated UUID and verifies matching name and UUID plus transient
(non-persistent) status before destruction. It never undefines a domain, confirms exact
UUID disappearance with bounded retries that accept only `VIR_ERR_NO_DOMAIN`, and makes
no calls through the destroyed domain object.
No host cgroup writes are performed by the test. The workflow itself needs privileged
runner setup to install/start libvirt and grant the ephemeral runner account group
membership; repository Python runs separately without root.

## Local safety check

The intended test is never run on a developer or production host. Safe local refusal
check (does not import libvirt or contact a daemon):

```sh
python3 -B - <<'PY'
import os, runpy
os.environ.pop('CGROUPSPY_RUN_GUEST_QUALIFICATION', None)
ns = runpy.run_path('tests/integration_guest.py')
try:
    ns['_require_environment']()
except ns['QualificationError'] as exc:
    assert 'opt-in missing' in str(exc)
else:
    raise SystemExit('unsafe: missing opt-in was accepted')
print('safe refusal verified')
PY
```

## Limitations and CI prerequisites

This proves cgroup visibility and management against the host's actual libvirt/QEMU
version; it does not boot an operating system, validate guest networking or storage, or
prove production hypervisor behavior. Runner images must provide a usable libvirt system
daemon, allow the runner account to access its socket after group membership is applied,
and expose the QEMU TCG accelerator and `machine-qemu-*`/libvirt-associated cgroup
placement. Ubuntu packaging, daemon socket activation, cgroup naming, CPU controller
placement, and runner policy can differ. Any mismatch should fail and be investigated;
there is no mock-based substitute for this acceptance gate. No real guest evidence exists
until this dedicated workflow has passed on both images.

## Active workload and migration gate

The separate `workload-qualification.yml` job adds an Ubuntu 24.04 GitHub-hosted
Linux check for CPU-active QEMU guests and a private-UNIX-socket same-host live
migration. It does not qualify cross-host migration, production hosts, or customer
workloads. It is restricted to non-draft same-repository PRs, read-only repository
permissions, credentialless checkout and a 12-minute timeout. The runner has a
second exact-context and explicit opt-in guard.

`tests/workload_qemu.py` launches two unprivileged TCG guests in uniquely named
transient systemd scopes. Scratch uses a short private path under `/tmp` so QMP and
migration UNIX socket paths remain below the platform `sockaddr_un` limit. Both
guests boot the same 1440 KiB floppy image with BIOS floppy boot order; guest code
writes a marker to port `0xe9` captured by QEMU's debug console before entering
its CPU spin loop. Exactly three shared windows must each contain both guests,
positive intervals, stable generations, and positive CPU deltas; these checks do
not impose a pressure threshold on nondeterministic CI. `analyse_contention` must
report a shared-window CPU overlap for both guests. QMP transfers state over a
private UNIX socket. Acceptance requires migration completion, source
`postmigrate`, a running destination, no continued source CPU usage, stable
within-generation source and destination deltas, positive destination CPU usage,
and an explicitly invalid cross-generation delta. It also requests sustained
analysis with `samples=4` and requires all three returned windows to be readable
and generation-valid. This does not require a positive sustained-pressure finding:
pressure availability and thresholds are nondeterministic. The JSON report includes
`sustained` rows (`requested_windows`, `valid_windows`, CPU windows, capacity,
qualified-window count and status) and NUMA rows when available. The gate prints
capability statuses, shared-window identities, migration and cleanup evidence. It
does not establish application-level guest correctness, contention causation,
cross-host transfer, or production safety.

Each exact generated unit is PID-bound and must resolve to exactly
`/machine.slice/<unit>` as an actual cgroup membership entry. Before cleanup, the
private PID file must identify a live PID in that cgroup and QMP `query-name` must
match the guest; the proven PID is retained rather than rereading a PID file that
QEMU may remove. Cleanup requests QMP
`quit`, waits for process disappearance, and may stop only that exact scope after
ownership was proven. It never kills a sudo or launcher process. Startup/exit
diagnostics are retained with private scratch on failure; ambiguous ownership is
a hard failure. Never run this test on a developer or self-hosted host. Failures
must be investigated, not skipped or converted to pass. A successful terminal
proof line records the shared windows, guest identities, overlap finding,
migration completion, destination running state, cross-generation invalidation,
sustained-window count, capability JSON, and verified cleanup.
