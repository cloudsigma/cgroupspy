# Operator and API reference

This page describes the 1.0.0 source API. Verify public artifact availability and installed version using the [installation guide](installation.md).

## Module map

| Module | Public entry points | Purpose |
|---|---|---|
| `cgroupspy.trees` | `Tree`, `GroupedTree`, legacy `VMTree` | Existing v1 filesystem/grouped API; compatibility-sensitive. |
| `cgroupspy.discovery` | `discover`, mount discovery helpers | Read namespace-visible cgroup mounts. |
| `cgroupspy.v2` | `V2Tree`, `V2Node` | Native unified hierarchy and controller interfaces. |
| `cgroupspy.vm` | `VMTree.discover`, `VM` | Read-only VM records across v1/v2. |
| `cgroupspy.metrics` | `snapshot`, `Snapshot` | Selected-resource samples and generation-safe deltas. |
| `cgroupspy.diagnostics` | `diagnose`, `analyse_contention`, `DiagnosticReport` | Conservative explanations from samples. |
| `cgroupspy.topology` | `Topology.discover` | Sysfs CPU/NUMA facts and placement advisories. |
| `cgroupspy.events` | `watch`, `Watcher`, `Event` | Read-only event and optional PSI notification observation. |
| `cgroupspy.units` | `parse_bytes`, `parse_rate`, `parse_cpu`, `format_bytes` | Explicit unit conversion. |
| `cgroupspy.policies` | `ResourcePolicy`, `PolicyPlan` | Plan/diff/apply for explicitly owned resources. |
| `cgroupspy.managers` | `LibvirtManager`, `SystemdManager` | Plan and explicitly apply supported runtime-only changes via the manager. |
| `cgroupspy.exporters` | `PrometheusCollector`, `OpenTelemetryExporter`, `main` | Optional integrations and standalone exporter. |
| `cgroupspy.cli` | `main`; `python -m cgroupspy` | Read-only operator commands. |

Imports for optional functionality should be done at point of use. Core runtime is dependency-free; optional integration imports are lazy.

## VM inventory

`VMTree.discover(root_path=None, version=None, **kwargs)` returns a refreshed
inventory usable as a context manager. Its keyword arguments include
`resolver`, `controller_map`, `libvirt_lookup` and `v1_subtree`. Use an exact
relative `v1_subtree` on v1 or a visible `root_path` on v2. See
[VM inventory](vm-inventory.md) for the scope and permission rules.
`version` is `1` or `2`; omitted selection prefers v2. `.vms` is iterable of VM records. `.refresh()` rescans and invalidates old records; `.close()` closes owned resources. `.get_vm_nodes(name)` returns all exact matches by name, raw path or resolved UUID. `.get_vm_node(name)` returns a unique record or `None`; ambiguity raises `ValueError` (including subclasses). Records expose `version` (integer), `name`, exact `raw_path`, `uuid` (text or `None`), `node` (native v1 `NodeVM` or v2 `V2Node`), `vcpus_by_id`, `iothreads_by_id`, and `emulator` (native node or `None`). `.is_stale()` reports replaced/removed native directories. `.snapshot(**kwargs)`, `.diagnose(interval=None)`, `.watch(**kwargs)` are convenience methods.

The legacy `cgroupspy.trees.VMTree` remains distinct: its `.vms` is dictionary-shaped and historic non-strict lookup behavior is retained; additive plural and strict lookup are documented in [compatibility](compatibility.md).

## Snapshots and units

`metrics.snapshot(vm, fields=None)` accepts a VM record with `.version`, `.name`, and `.node`; optional fields are a subset of `cpu`, `memory`, `pressure`, `io`, `vcpus`. Empty selection still returns identity/timestamp. Unknown fields raise `ValueError`; stale or changed cgroup identity raises `RuntimeError`. `Snapshot.to_dict()` returns JSON-safe primitives. `Snapshot.delta(before)` takes another Snapshot or its dictionary and yields `interval_seconds`, `generation_stable`, `counter_deltas`, `rates`, `cpu_cores`, `cpu_percent`, `throttled_periods_pct`, `oom_kills`, `memory_current_bytes`, `memory_max_bytes`, memory delta, per-device and aggregate I/O rates, vCPU rates, per-index `vcpu_throttled_periods_pct`, and PSI stall deltas. `metrics.capabilities(vm)` reports per-interface `available`, `unavailable`, `denied`, `unsupported`, `invalid`, `error`, or proven `unlimited` states without changing legacy snapshot statuses. Detailed fields and v1/v2 differences are in [metrics](metrics.md).

Units are explicit: CPU use is normalized to CPU-seconds divided by elapsed wall-seconds (`cpu_cores`); throttled periods are percent; memory is bytes; I/O rates are bytes/second and operations/second; PSI `total` is microseconds; per-sample native CPU counters retain their documented source unit. v1 CPU accounting commonly reports nanoseconds; v2 reports microseconds. Do not compare raw values without their unit.

`availability` uses `available`, `unavailable`, `denied`, `unlimited`, or `error`. `None` means unavailable/invalid, not numeric zero. Memory `max_bytes: null` plus `unlimited` means an explicit unlimited maximum; unavailable has a different status.

## Diagnostics and CLI

`diagnostics.diagnose(vm, interval=None)` returns `DiagnosticReport` with `.summary()` and `.to_dict()`. `analyse_contention(vms, interval=0.25, samples=1)` uses shared sample rounds and returns per-VM reports, including measured CPU/I/O overlap and placement observations; it does not prove causality. Use `samples=4` (CLI: `contention --samples 4 --json`) for three shared windows. The additional `sustained` and `numa` rows distinguish repeated full CPU stalls from near-capacity pressure and report measured memory placement where possible. Intervals must be finite and greater than zero, at most 60 seconds; invalid values raise `ValueError`.

`python -m cgroupspy` commands: `list`, `top`, `inspect`, `diagnose`, `pressure`, `topology`, `doctor`, `contention`. Options include `--root`, `--cgroup-version 1|2` (`--version` alias), `--vm NAME|UUID|RAW_PATH`, `--interval`, `--json`; `top --repeat` explicitly repeats. Ambiguous/missing selections fail safely. CLI errors print to stderr and return status 2. `--libvirt` is an explicit opt-in read-only lookup, never default. Details and examples: [CLI](diagnostics.md).

## Events

`events.watch(vm_or_node, timeout=1.0, psi=None)` returns a context-managed iterator of `Event` values. `poll(timeout=None)` yields the next event or no event at timeout; `.to_dict()` serializes an event. The default watcher observes native v2 event files and can register explicit PSI trigger requests on supported v2 files. `events.watch_v1(vm, timeout=1.0)` is a separate bounded, pull-based sampler for selected v1 signals; it is not a promise of kernel notifications for every v1 event. Neither watcher changes resource limits. Unsupported files/endpoints remain unavailable; see [events](events.md) for exact inputs and cleanup.

## Topology and units

`Topology.discover(sys_root='/sys/devices/system')` returns topology with `.to_dict()`, integer-set `.online_cpus`, `.check(vm)` findings, and `.check_all(vms)`. Findings are JSON-safe dictionaries with code/message/severity. They compare placement to visible topology; they cannot establish contention causation. See [topology](topology.md).

`parse_bytes(value)` returns a nonnegative byte count; binary suffixes use powers of 1024 and decimal suffixes use powers of 1000. `parse_rate(value)` returns bytes/second. `parse_cpu(value)` returns number of cores (a positive finite numeric quantity). `format_bytes(value)` formats a byte count. Booleans, negative values, malformed/ambiguous syntax, and non-finite values are rejected with `ValueError`.

## Native v2 and policies

`V2Tree(root_path, writable=False, delegated=False, ...)` and native nodes expose kernel-native controller state; the default is read-only. Mutations require explicit writable/delegated construction plus caller ownership. `ResourcePolicy(...).plan(vm_or_v2node)` creates a diffable plan; `.diff()` and `.to_dict()` are safe planning operations. `.apply(ownership_confirmed=True)` is an explicit write operation and may partially apply: inspect `ApplyError` details and read back state. These APIs do not own or coordinate libvirt/systemd. See [v2](cgroup-v2.md), [control extensions](control-extensions.md), and [policies](policies.md).

## Manager adapters

Optional manager adapters in `cgroupspy.managers` provide dry-run plans and
explicitly requested runtime-only operations for supported libvirt and systemd
settings. They verify manager identity and read back requested state; unsupported
or incompatible settings fail closed. They do not use fallback cgroup writes.
Exact inputs, limits, partial-apply behavior and non-persistence guarantees are
documented in [policies](policies.md#manager-native-runtime-coordination).

## Exporters

Prometheus collection can use `PrometheusCollector(vm_source)`; OpenTelemetry uses `OpenTelemetryExporter(meter, vm_source).register()`. The one-shot exporter CLI is `python -m cgroupspy.exporters --once`; serving mode is loopback-only. Prometheus and OpenTelemetry dependencies are optional. See [exporters](exporters.md).
