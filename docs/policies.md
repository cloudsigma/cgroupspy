# Declarative resource policies (cgroup v2)

`cgroupspy.policies.ResourcePolicy` validates a sparse desired configuration and
creates an inspectable plan. Omitted arguments do not change a setting. The
literal string `max` explicitly requests unlimited for memory/pids and I/O
ceilings. CPU cores are converted to `cpu.max` quota using the period currently
reported by the target; `cpu_cores=2` means two cores, not a percent. The
resulting quota must be an integer of at least 1000 usec. The sparse I/O form
requires one major:minor device, and `read_bps='max'` is accepted explicitly.
Memory strings accept the exact
IEC/SI units supported by `cgroupspy.units` (`GiB` is binary, `GB` decimal).
Rates use byte/s strings such as `MiB/s`; bare numeric rates mean B/s. I/O
settings apply to one explicit major:minor `device`.

```python
policy = ResourcePolicy(cpu_cores=4, memory_high='14GiB',
                        memory_max='16GiB', device='8:0', read_iops=5000)
plan = policy.plan(native_v2_node)
print(plan.to_dict())       # reads capabilities/files and shows the diff
result = plan.apply(ownership_confirmed=True)
```

Planning and `diff()` are read-only. Inventory VM records are always
inspection-only, even when they reference a native node; they are manager-owned.
Apply accepts only an explicitly supplied native v2 node whose tree was opened
with `writable=True, delegated=True`, and requires a positive caller assertion
that the selected subtree is unmanaged. The assertion is not authorization.
Known systemd/libvirt paths are refused. No controllers are enabled, processes
migrated, v1 controls altered, or manager interfaces bypassed.

Apply requires `ownership_confirmed is True` (not merely a truthy value), checks
that no path component is a systemd `.scope`, `.slice` or `.service` or a
libvirt-managed component, and pins the target directory descriptor throughout
preflight and writes. Target identity and every planned value are checked before
any mutation and identity is rechecked for each command. Finite memory max is
raised before memory high when the requested max exceeds the current finite max;
otherwise memory high precedes memory max. I/O verification is scoped to the
requested device and desired keys, preserving unrelated device fields. A no-op
returns
`status='no-op'`; successful changes return `status='applied'`. `ApplyError`
reports `original_error`, completed fields and `failed_field`; earlier writes
remain applied and there is no atomicity or automatic rollback. A mismatch or
concurrent change fails closed. Kernel availability, permissions, resource
limits and controller configuration can prevent application; readback is the
acceptance evidence, not the plan alone.

CPU lists are bounded to index 1,048,575 and require canonical sorted,
nonoverlapping ranges without leading zeros. Boolean, non-finite and invalid
numeric inputs are rejected; v1 controls are not written. The implementation
does not infer safe ownership from path names, choose CPUs from topology, or
promise a transaction. Linux control writes are non-transactional: if a later
write or readback fails, `ApplyError` reports completed fields and the failed
field, while earlier mutations remain in effect.

`cpu_cores='max'` clears the quota without changing the period. The high-level
policy accepts at least 0.01 cores and a whole quota of at least 1,000 µs at
the target's current period. Use the native API for kernel-specific cases.
Zero I/O rates are not an unlimited sentinel; use `'max'`. Memory limits below
current usage carry a warning; changing them can block for reclaim or cause
an OOM kill. A supplied finite memory high watermark cannot exceed a supplied
finite maximum. A missing interface stays visible in the dry-run report and
prevents application. Re-plan after changes; replay of a stale plan is refused.

`memory.high` is a reclaim/throttling watermark, not a hard cap: tasks can
exceed it while reclaim is attempted. CPU quota limits sustained CPU time;
`cpu.stat` throttling counters help observe periods in which the quota bound
was reached. A dry-run plan reports intended changes and capability findings
only; it does not prove that the kernel will accept them or that an apply has
occurred. These policy APIs are unreleased source-tree functionality, not part
of PyPI 0.3.1. Migration from 0.3.1 adds no implicit writes: identify a
separately owned delegated subtree, use explicit v2 nodes, and opt into apply
only after reviewing ownership and diff.
