# VM cgroup inventory

`cgroupspy.vm.VMTree` is the additive, read-only inventory API in this development source tree; it is not part of published PyPI 0.3.1. It does not replace the v1 `cgroupspy.trees.VMTree` API. A caller may explicitly choose a
visible subtree and hierarchy version:

```python
from cgroupspy.vm import VMTree

with VMTree.discover('/sys/fs/cgroup/unified', version=2) as inventory:
    for vm in inventory.vms:
        print(vm.name, vm.raw_path, vm.vcpus_by_id)
```

Without a root, discovery selects a matching mounted hierarchy, preferring v2
when the caller leaves `version` unspecified. It does not merge v1/v2 scopes.
The caller may provide `resolver(name, native_node)` to obtain an authoritative
UUID. `libvirt_lookup=True` opts into lazy `libvirt` import and a read-only
connection; the lookup must return the exact domain name and a valid domain ID.
If no trusted result exists, `.uuid` is `None`. Never infer UUID from cgroup
name text.

For a known v1 guest, pass its exact relative cgroup path under the
controller mounts. For example, on a host with numbered systemd scopes:

```python
with VMTree(version=1, v1_subtree=r'machine.slice/machine-qemu\x2d42\x2dweb.scope',
            libvirt_lookup=True) as inventory:
    for vm in inventory.vms:
        print(vm.name, vm.uuid)
```

Use the actual directory spelling, not a decoded VM name. Check the returned
UUID against the intended live domain. This limits the walk on each v1 mount
without scanning sibling slices that the caller may not be allowed to list.
Missing subtrees are not created. A scoped inventory includes only records
whose exact raw path equals or descends from the complete selector; missing or
below-VM selectors never return an ancestor. Permission errors during selected
walks and descendant checks propagate, and a failed refresh preserves the
previous inventory. Without the option, discovery retains the full legacy walk.
Use `root_path` instead for a v2 subtree.

Each record exposes `.version`, `.name`, exact `.raw_path`, `.node` (native
V2Node or v1 NodeVM), `.vcpus_by_id`, `.iothreads_by_id` and `.emulator`.
Indexes use the decimal suffix of exact `vcpuN` and `iothreadN` children,
including children in a nested v1 `libvirt` subgroup. The emulator is exposed
separately so arbitrary child ordering cannot mistake it for a vCPU.

`get_vm_nodes(name)` returns every exact name or raw-path match;
`get_vm_node(name)` returns `None` when absent and raises `ValueError` for
ambiguity. Refresh creates new records. Each record captures its native cgroup
directory identity (`st_dev`, `st_ino`) at discovery; `is_stale()` detects
removal/replacement, and `snapshot()`, `diagnose()` and `watch()` refuse stale
handles. Call `refresh()` and reacquire a VM after churn. These checks identify
cgroup directory replacement, not guest identity across libvirt lifecycle
changes.

This inventory is not a management interface and does not create cgroups,
enable controllers or migrate tasks. Explicit roots scope discovery to the
provided namespace-visible tree. v1 and v2 native node semantics and resource
units remain distinct. Optional integrations are imported only when called.

### Identity and churn

Automatic discovery prefers v2. On ambiguous mount roots specify `root_path`
and `version` explicitly; selecting v1 groups the namespace-visible controller
mounts under their common parent. An explicitly selected, recognized v1
controller directory limits the read-only scan to that controller. Resolve a
VM by exact raw scope path or its verified UUID when names collide. For
`machine-qemu\x2d42\x2dweb\x2d01.scope` the candidate name is `web-01` and
libvirt must return both that name and domain ID 42. The optional system
connection is read-only and closed after every scan. An injected resolver is
trusted to supply correct identities. Nested v2 `libvirt` groups and direct
vCPU, I/O thread and emulator layouts are supported; direct groups take precedence.

A successful refresh or close invalidates existing VM records. A failed refresh
leaves the earlier inventory open. Directory identities cannot certify a live
migration or replace a hypervisor's lifecycle notifications. Re-resolve by UUID
at the destination; never combine counter samples across changed identities.
