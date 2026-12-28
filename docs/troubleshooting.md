# Troubleshooting

## Inventory is empty or discovery fails

Discovery sees only cgroup mounts and groups visible in the current mount namespace. Check `/proc/self/mountinfo`, the container's mount namespace, and the path supplied to `root_path`/`--root`. Try `doctor --json`; choose `--cgroup-version 1` or `2` explicitly if the host has a hybrid hierarchy. Do not use a guessed host path or merge v1/v2 manually. An empty inventory can be valid.

## A name matches more than one guest

This is an identity ambiguity, not a reason to pick the first result. Use `get_vm_nodes(name)` to inspect candidates and select an exact raw cgroup path or trusted UUID. UUID lookup from libvirt is opt-in (`libvirt_lookup=True` or CLI `--libvirt`) and read-only; absent optional libvirt, denied connection, or unmatched domain leaves UUID unset.

## A VM becomes stale or sampling raises `RuntimeError`

Cgroups can disappear or be recreated between discovery and sampling. A VM record is scoped to its directory generation; refresh the inventory and resolve again. Do not combine counters from different inodes or infer that the replacement is the same guest.

## A value is `None`, missing, or unavailable

Check the field's availability status. `unavailable` commonly means missing controller/file or unsupported kernel; `denied` means permission; `error` means malformed data or another read error. `unlimited` is a distinct valid state (for example v2 memory max). A real zero is still zero. Never substitute zero for unknown.

v1 and v2 expose different controller files, units, and capabilities. PSI pressure files are generally a v2 feature; v1 pressure can be unavailable. Per-vCPU data exists only where matching vCPU cgroup nodes are identified. I/O thread records are not vCPU records.

## CLI reports a missing/ambiguous VM or exit code 2

Check `python -m cgroupspy --help`, option placement, selected root/version, and spelling. Commands other than `list`, `doctor`, `top`, `topology`, and `contention` require `--vm`. The selector accepts a guest name, UUID, or exact raw path, but collisions fail closed. CLI input errors are written to stderr with status 2.

## CLI `top` prints once

That is the safe finite default. Add `--repeat SECONDS` for repeated output; refresh is bounded and inventory is rescanned. A guest removed during the interval may be omitted. Keep output and intervals bounded for scripts.

## PSI watcher does not return events

No event may have occurred during the timeout, PSI trigger registration may be unsupported/denied, or the kernel may not expose the selected files. `poll()` timeout is not itself an error. Close the watcher via `with` or `.close()`.

## Exporter metrics are absent

Optional client libraries are not core dependencies. Prometheus text one-shot mode does not require the client, but a registry/listener does. Confirm the visible cgroup root and availability statuses. Collectors isolate per-VM errors; absent metrics are preferable to invented zeroes. Listener hosts are restricted to loopback. Do not expose telemetry externally without separately approved network/security configuration.

## Policy apply fails or partially completes

A plan can be read-only while `apply` is an explicit write. Verify caller ownership and delegation, controller availability, current node identity, and reviewed diff. `ApplyError`/result details report partial completion; no transaction/rollback is implied. Stop and inspect/read back state before retrying. Do not target manager-owned scopes.
