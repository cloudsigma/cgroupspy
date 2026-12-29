# Event monitoring

The watcher API in this development checkout is additive and read-only; it is not part of the published PyPI 0.3.1 package. Availability depends on kernel event files and permissions.

`cgroupspy.events.watch(vm_or_node, timeout=1.0, psi=None)` returns a context-managed, iterable `Watcher`. It accepts a VM-like object with `.node` and optional `.is_stale()`, or a native `cgroupspy.v2.V2Node`. Import is additive; there is no dependency on `cgroupspy.vm`.

`Watcher.poll(timeout=None)` waits no longer than the configured `timeout` cadence (and clamps a supplied timeout to that cadence), then returns an event or `None`. `close()` is idempotent. Events expose `.type`, monotonic `.timestamp` (wall-clock fallback on runtimes lacking monotonic support), and `.to_dict()` with JSON-safe values. Iteration blocks in bounded intervals until an event or close.

The watcher retains an anchored directory descriptor and no-follows interface opens. It reads `cgroup.events`, `memory.events`, and `memory.events.local` when present. State changes produce `lifecycle` events (`populated`, `frozen`) or `memory` events (including `high`, `oom`, and `oom_kill` counters). Counter decreases are reported with `reset: true`. Multiple file changes observed in one read are coalesced into one event. A changed or disappeared directory generation produces `removed`. Native `select.poll` readiness is processed alongside bounded state checks. Lifecycle and memory changes observed together are queued separately so neither is lost. PSI trigger `POLLPRI` readiness produces a `pressure` event with `resource`, `scope`, `threshold_usec`, and `window_usec`; this identifies the trigger that fired and does not claim a measured stall amount. `POLLERR`, `POLLHUP`, or `POLLNVAL` retires the affected PSI descriptor to prevent a readiness spin.

## PSI trigger opt-in

No pressure trigger is installed by default. Explicit `psi` may map a pressure interface (`cpu.pressure`, `memory.pressure`, or `io.pressure`) to one or more mappings, for example:

```python
watcher = watch(vm, psi={
    'memory.pressure': [{'scope': 'some', 'threshold_usec': 10000,
                         'window_usec': 1000000}]
})
```

Each trigger requires `scope` equal to `some` or `full`, a positive integer `threshold_usec` no greater than `window_usec`, and integer `window_usec` between 500000 and 10000000 inclusive (Linux PSI limits). Repeating a resource/scope pair is rejected. Trigger installation opens the pressure file with `O_RDWR`, writes the kernel PSI trigger syntax without truncating, verifies the complete write, and keeps the descriptor open for polling. This requires an explicitly writable **and delegated** `V2Tree`; read-only monitoring never writes. The delegation flag asserts caller ownership; it does not grant kernel permissions. Unsupported PSI interfaces, permission denials, or invalid triggers fail watcher setup, and all descriptors opened during failed setup are closed. PSI notifications are surfaced as `pressure` events only when the poller reports `POLLPRI`; regular-file fixtures do not emulate kernel PSI notification semantics. Event delivery remains pull-based: callers must poll the watcher.

## Limits

Native v2 events and explicit opt-in bounded v1 sampling are supported. Default `watch(vm)` rejects v1 with `NotImplementedError`; no v1 counters or units are inferred. Missing optional event files are tolerated, but no lifecycle guarantees can be made without native lifecycle files. Directory inode/device identity detects replacement at the selected path when the parent still resolves it; if a subtree disappears, a `removed` event is emitted once and the watcher releases its descriptors and closes. The watcher does not own or close the caller's tree. It does not freeze, thaw, migrate, or otherwise mutate a workload. PSI trigger registration is an explicit kernel write as described above and requires a separately owned writable delegated v2 subtree; it cannot be done through read-only inventory.

## Explicit v1 polling

For a VM record from `cgroupspy.vm.VMTree` with `version == 1`, opt in with
`watch_v1(vm, timeout=1.0)`. This is bounded, pull-based sampling (timeout is
clamped to 0.01–60 seconds), not a kernel notification mechanism. It samples
native `memory.failcnt` and recognized `memory.oom_control` fields, plus
`freezer.state` when a freezer controller is present. `THAWED`, `FREEZING`, and
`FROZEN` are retained as native lifecycle values; a missing or malformed file is
not reported as thawed. The former is a
memory-limit failure count, not an OOM kill count; `under_oom` is a current
state indicator. No v1 PSI or callback notification is synthesized. Missing,
denied, malformed, and changing/disappeared records are not treated as proof
of unsupported kernel features. Default `watch(vm)` continues to reject v1.
