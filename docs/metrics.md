# VM resource snapshots

`cgroupspy.metrics.snapshot(vm, fields=None)` takes a read-only sample from the duck-typed VM record (`version`, `name`, `node`, and optionally `vcpus_by_id`/`iothreads_by_id`). `fields` may select any of `cpu`, `memory`, `pressure`, `io`, and `vcpus`; omitted means all. It returns `Snapshot`; `to_dict()` produces JSON-safe native values and `delta(before)` computes rates against a prior Snapshot (or its dictionary). The `version` field identifies cgroup v1 or v2; it is separate from the cgroupspy package version.

Every sample contains `version`, `name`, `generation`, `timestamp_monotonic`, `availability`, and `counters`. Generation is the absolute cgroup path plus `st_dev` and `st_ino`; v2 identity is obtained by `fstat` on the directory descriptor from the owning tree (not by path-only stat). Unknown identity fails closed and invalidates deltas. The timestamp uses `time.monotonic()` when available, then `CLOCK_MONOTONIC` (including a Linux ctypes fallback on Python 2.7), and finally wall time only if unavailable; non-positive elapsed time invalidates rates.

* `cpu`: `usage_native` is raw kernel counter, `usage_unit` is explicitly `usec` for v2 and `ns` for v1, `throttled_periods`, `periods`, `throttled_usec`, `throttled_periods_pct`, and `entitlement_cores`. Entitlement is quota/period from `cpu.max` or v1 `cpu.cfs_quota_us` and `cpu.cfs_period_us`; a v2 `max` quota is explicitly unlimited. `counters.cpu_usage_seconds` is normalized to seconds. v1 reads `cpuacct` and `cpu` controllers separately; v2 reads `cpu.stat`.
* `memory`: `current_bytes`, `max_bytes`, `oom_kills`, `events`. Delta includes `memory_current_delta_bytes`. `max_bytes: null` plus availability `unlimited` means a kernel `max`; unavailable/denied remain distinguishable in `availability`. A real zero remains zero. v1 memory fail count is not mislabeled as OOM kills.
* `pressure`: `cpu`, `memory`, `io` map to PSI `some`/`full` rows with avg10/60/300 and total. Missing files map to null.
* `io.devices`: device-id keys map to `rbytes`, `wbytes`, `rios`, `wios`. v1 reads only Read/Write operation rows from `blkio.throttle.io_service_bytes` and `.io_serviced`, ignoring Sync/Total. Delta provides per-device `io_devices` rates: `read_bytes_per_sec`, `write_bytes_per_sec`, `read_iops`, `write_iops`; devices newly appearing or disappearing are marked `new_or_removed`, and decreasing counters are null/reset rather than negative. Sum the device rates for aggregate rates.
* `vcpus`: keyed by available `vcpus_by_id` entries; each entry reports raw usage, unit, availability, and normalized `usage_seconds`. v1 reads `cpuacct.usage`; v2 reads per-vCPU node `cpu.stat` `usage_usec`. I/O threads are not relabeled as vCPUs.
  Each entry also reports its own `quota_us`, `period_us`, `entitlement_cores`,
  `entitlement_status`, `periods` and `throttled_periods`. A parent with unlimited
  quota can still have limited vCPU children.

`availability` values are `available`, `unavailable` (absent/unsupported), `denied` (permission), `unlimited`, or `error` (malformed/other read failure). Delta returns `interval_seconds`, `generation_stable`, `counter_deltas`, `rates`, `io_devices`, `vcpu_rates`, `memory_current_delta_bytes`, and `pressure_stall_deltas_usec` (PSI `total` deltas for `some`/`full`). A changed/unknown generation, counter reset, invalid clock interval, or missing baseline produces null rates. The sampler does not walk descendants, so aggregate values are not double-counted.

## Interval results

`after.delta(before)` provides `cpu_cores` (CPU seconds per elapsed second),
`throttled_periods_pct` (100 times the change in throttled periods divided by
the change in total periods), `throttled_usec`, `oom_kills`, and aggregate
`io_read_bytes_per_sec`, `io_write_bytes_per_sec`, `io_read_iops` and
`io_write_iops`. An aggregate is unavailable if any contributing device lacks a
baseline or counter; missing values are not zeros. This is host block-device
accounting, not necessarily the guest's logical disk throughput. `vcpu_rates`
uses the vCPU's own directory generation and never includes I/O threads.
`vcpu_throttled_periods_pct` maps each vCPU index to its own interval percentage,
or null for an invalid baseline, reset, replacement, no elapsed periods, or
more throttles than elapsed periods. Removed child indices remain in this map
with null evidence; `vcpu_rates` still describes current indices only.
Positive percentages produce a separate `vcpu_throttling` finding. When vCPUs
are present, a starvation finding requires measured zero throttling for every
child in every window. Unknown is not zero. Do not sum child percentages or
add them to the parent figure.

A grouped v1 record retains the identities of all backing controller directories.
A native v2 sample reuses one anchored directory for the aggregate file reads.
Sampling is not atomic; a detected replacement during collection raises
`RuntimeError` rather than returning a mixed sample. `fields=[]` selects only
identity and timestamp; unknown resource names raise `ValueError`.

`metrics.capabilities(vm)` provides additive per-interface status strings. A
missing path is `unavailable`, permission errors are `denied`, kernel
unsupported errors are `unsupported`, malformed successful reads are
`invalid`, and proven native unlimited limit values are `unlimited`. These
statuses do not change the existing legacy snapshot availability fields.
`Snapshot.delta(before)` also exposes `cpu_percent`, equal to `cpu_cores * 100`
(one fully occupied CPU is 100%; multi-core use may exceed 100%).
