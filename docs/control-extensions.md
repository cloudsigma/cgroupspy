# Typed control extensions

These additions preserve native kernel units and existing raw interfaces. V2
mutation still requires a `V2Tree(writable=True, delegated=True)` selected by
the caller; the library does not enable controllers or infer ownership.

## Membership and batches

V1 controllers expose `attach_process(pid)`, `attach_processes(pids)`,
`attach_thread(tid)`, and `attach_threads(tids)`. Process operations write
`cgroup.procs`; thread operations write `tasks`. V2 provides the same methods,
targeting `cgroup.procs` for processes and `cgroup.threads` for threads.
Inputs are validated before the first command; booleans, zero, negative and
non-integer IDs are rejected. Batch errors retain `failed_record`,
`original_error`, completed-record aliases, and zero-based `record_index`;
successful earlier commands are not rolled back.

## V2 controls

`node.cpu.set_quota(quota_us)` changes only the quota in `cpu.max`, preserving
its current period; `None` means `max`. Finite quota is at least 1000
microseconds. `cpu.max_burst` is an integer microsecond property.
`memory.peak`, `memory.swap_peak`, `memory.swap_events`, and
`memory.numa_stat` expose kernel data;
NUMA output preserves its keyed per-node fields.

`node.hugetlb.sizes` lists detected page-size names. Index with a kernel name,
for example `node.hugetlb['2048kB']`, for `.current` byte usage, `.max` (or
`None` for `max`), and `.events` counters. `node.io.reset_weight('major:minor')`
resets that device override to the kernel's default. `io.set_max` rejects zero
and boolean numeric limits; `None` remains the explicit unlimited value.

`freeze(timeout=1.0)` and `thaw(timeout=1.0)` submit a request and wait for the
actual `cgroup.events` state, returning `True` on completion. Timeout is a
finite non-negative number of seconds; expiration raises `OSError` with
`errno.ETIMEDOUT`. The request is not rolled back on timeout, and the kernel
may complete it later. No live kernel behavior is inferred from filesystem
fixtures.
