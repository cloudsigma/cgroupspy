# Changelog

## 1.0.0 - 2026-12-29

* Add VM-aware, read-only inventory across cgroup v1 and v2. v1 inventory
  can be bounded to an exact relative `v1_subtree`; v2 can select a visible
  mount or subtree with `root_path`. Exact raw paths, collision-aware lookup,
  optional verified UUID resolution, vCPU/I/O-thread indexing, and stale-node
  detection avoid relying on child order or guessed guest identity.
* Add normalized resource snapshots and interval deltas for CPU, memory,
  pressure, I/O and per-vCPU observations; add explicit units, availability
  states, identity checks and reset/unknown handling. Parent and per-vCPU quota
  and throttling are reported separately; unavailable evidence is never zero.
* Add bounded diagnostics and CLI inventory, inspection, topology, pressure,
  contention and doctor commands; add read-only event monitoring, topology
  discovery and optional Prometheus/OpenTelemetry exporters. Add declarative
  cgroup v2 policy planning and explicit apply APIs. Use the optional libvirt
  and systemd adapters for supported runtime-only manager changes; they do
  not fall back to writing managed cgroup files.
* Distinguish sustained CPU pressure from starvation risk. Incomplete vCPU
  evidence suppresses starvation findings, not measured throttling. Scoped
  v1 discovery never returns an ancestor for a missing selection, and a
  failed refresh preserves the last inventory. Add typed interfaces and a
  searchable operator guide with migration examples.
* Preserve the legacy v1 tree APIs, Python 2.7 and Python 3.6+ core runtime
  contract, and native v2's read-only-by-default behavior. New inventory and
  observation APIs do not manage guest lifecycle. Mutating tree, delegated v2,
  PSI-trigger and policy-apply operations remain explicit and can affect live
  cgroup state; coordinate ownership with libvirt/systemd.
* Keep cgroup v1 and v2 native layouts, paths and units distinct. See the
  [migration guide](docs/migration.md), [compatibility contract](docs/compatibility.md),
  and [operator reference](docs/reference.md).

## 0.3.1

* Clarify ownership and cleanup of file descriptors when opening cgroup v2
  paths, including failure to set close-on-exec. Add regression coverage for
  cleanup on error and close descriptors held by tests.
* Make existing `None` returns explicit in v1 lookups and file interfaces.
* Preserve the Python 2.7 and Python 3.6+ runtime contract. The release workflow
  now checks the signed source and published files independently of package builds.

## 0.3.0 - 2026-10-29

### Added

* An explicit, read-only-by-default `cgroupspy.v2` API with native CPU, memory,
  cpuset, task-limit and I/O controller views; lifecycle, membership, capability
  and PSI reads; and explicit delegated mutation methods.
* Namespace-aware v1/v2 mount discovery, including co-mounted controllers,
  custom mount names, escaped mountinfo paths, and bind-mounted roots.
* Multiple logical controller views for co-mounted v1 directories, preserving
  existing primary `.controller` and `.controller_type` behavior on exact mounts.
* Optional v1 `create_missing`, `read_only`, and `controller_map` constructor
  arguments; explicit snapshot refresh; grouped raw-path and plural lookup.
* Modern libvirt `scope/libvirt/{emulator,vcpu*}` fallback while retaining the VM
  scope aggregate and legacy direct-child lookup.
* `Controller.get_content(..., strict=True)` to propagate filesystem errors and
  `CpuSetController.memory_pressure_rate` to expose the numeric measurement
  alongside the historical boolean property.
* Separate v1 and v2 batch-write errors retaining progress, failed record, and
  original kernel error. Earlier successful commands remain applied.

### Fixed

* Multiple requested v1 subgroups now remain siblings; overlapping prefixes
  reuse nodes instead of creating unintended nested paths or duplicate nodes.
* Root lookups, bytes-name deletion and VM lookup, stale-node cleanup, and
  traversal during expected descendant disappearance.
* Safe immediate v1 controller aliases remain visible in `Tree`; grouped views
  deduplicate the same physical controller while keeping all logical views.
* Existing regular files are rejected as successful cgroup creation targets.
* Device permission bits, device/throttle input validation, blkio aggregate
  parsing, descriptor discovery, and multi-record command writes.
* Trailing spaces in both block-I/O write-throttle filenames.
* v1 OOM control writes serialize only the writable `oom_kill_disable` flag.

### Compatibility and tooling

* Retained Python 2.7/Python 3.6+ metadata, v1 byte paths, `IntegerFile`'s
  `None`/`-1` mapping, historical grouped paths, and default subgroup creation.
* Unsafe child names, traversal, escaping/nested symlinks, malformed device
  permissions and invalid CPU ranges are intentionally rejected. See the
  [compatibility notes](docs/compatibility.md).
* Added PEP 517 build configuration with legacy build requirements, universal
  wheel configuration, distribution metadata, source-distribution tests/docs,
  and interpreter-specific test dependencies.
* Added GitHub and refreshed GitLab CI matrices, distribution checks, and
  opt-in Linux kernel integration coverage. Removed the stale Travis config.
  Private snapshot triggers retain the branch variable, add the exact commit,
  and fail on HTTP errors; trigger acceptance does not certify downstream success.
* Kept nose2's original generated cases and added regression fixtures. Local
  verification does not replace the remote interpreter matrix, Linux kernel
  integration, or a Turlo consumer test. See [testing](docs/testing.md).

## 0.2.3 - 2024-03-19

* Tolerated an external creator winning the cgroup `mkdir` race by handling
  `EEXIST` ([upstream PR #11](https://github.com/cloudsigma/cgroupspy/pull/11)).
* Bumped the package version to 0.2.3.

Earlier history is available in the repository's Git tags and commit log.
