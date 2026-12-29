# Migration notes

## Migration to the 1.0.0 API

Version 1.0.0 adds cross-version inventory and observation APIs alongside the
legacy v1 interfaces. When upgrading from 0.3.1, keep existing tree callers
on `cgroupspy.trees` and migrate monitoring code separately. The names cgroup
v1 and v2 describe kernel interfaces, not the package version. For a restricted
v1 account, pass the exact raw relative `v1_subtree` to the new inventory
before discovery; a VM selector applied after a full scan is not equivalent.
See [VM inventory](vm-inventory.md) for an example.

## Keep the legacy v1 API where compatibility matters

`cgroupspy.trees.VMTree` remains a legacy v1 grouped-tree API with dictionary-shaped `.vms` and historical selection behavior. Existing applications may continue using it. New code needing strict collision handling can use `get_vm_nodes(name)` and `get_vm_node(name, strict=True)` when available; inspect all matches before choosing.

For new cross-version read-only work, use `cgroupspy.vm.VMTree.discover(...)`. Its `.vms` is an iterable of VM records rather than a dictionary. Each record has a native node (`NodeVM` for v1 or `V2Node` for v2), and indexes vCPU/I/O thread roles by numeric suffix. Do not pass it to code that assumes legacy `.vms` keys or controller aliases.

## Preserve unit semantics

Do not treat v1 controller files and v2 files as interchangeable strings. v1 CPU accounting can be nanoseconds while v2 `cpu.stat` uses microseconds; native v1 memory limits may use sentinel values while v2 uses `max`; v2 I/O device accounting and v1 blkio controllers have different layouts. Use the metrics normalization for cross-version comparisons, and retain availability/status alongside each value. See [metrics](metrics.md) and [compatibility](compatibility.md).

## Replace README-era positional assumptions

Never assume `vm.children[0]` is a vCPU. Use `vcpus_by_id[number]`, `iothreads_by_id[number]`, and `.emulator`. A guest name is not a UUID. Select by a trusted UUID or exact `.raw_path` when names collide. A record becomes stale on inventory refresh/churn; reacquire after refresh rather than continuing to sample a stale node.

## Adopt read-only surfaces incrementally

1. Confirm mounted hierarchy and namespace with `doctor` and `list`.
2. Inspect one guest and compare raw v1/v2 node data with normalized snapshots.
3. Add interval metrics and handle `None`/availability explicitly.
4. Add diagnostics as observations, not causal proof.
5. Add events/exporters only after reviewing their optional dependencies and data exposure.
6. Treat policy writes as a separate operational change: caller ownership, delegated scope, reviewed diff, explicit apply, and readback are mandatory.

See [recipes](recipes.md) for runnable patterns and [troubleshooting](troubleshooting.md) for common migration issues.
