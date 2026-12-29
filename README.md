cgroupspy
=========

cgroupspy is a Python library and command-line toolkit for Linux control
groups. On a VM host, use it to identify guests, measure resource usage and
distinguish CPU throttling from pressure without changing the running VMs.

Version 1.0.0 adds read-only VM inventory, metrics, diagnostics and optional
monitoring integrations for cgroup v1 and v2. It retains the legacy v1
`Tree`, `GroupedTree` and `VMTree` APIs. The dependency-free core supports
Python 2.7 and Python 3.6 or newer. Use a supported Python version for new
deployments. Real cgroup access requires Linux.

Installation
------------

Choose **one** of these methods in a fresh virtual environment. Both install
cgroupspy 1.0.0. The earlier [0.3.1 release](https://pypi.org/project/cgroupspy/0.3.1/)
does not include the VM inventory or CLI.

**[PyPI](https://pypi.org/project/cgroupspy/1.0.0/)** (recommended):

```sh
python -m pip install 'cgroupspy==1.0.0'
```

**[GitHub release](https://github.com/cloudsigma/cgroupspy/releases/tag/v1.0.0)**
(direct wheel download with SHA-256 verification):

```sh
python -m pip install 'https://github.com/cloudsigma/cgroupspy/releases/download/v1.0.0/cgroupspy-1.0.0-py2.py3-none-any.whl#sha256=84416f81218b12c7a227e495e787268be67358185781d18a341ce89ce19f2297'
```

For a manual install, download the wheel or `cgroupspy-1.0.0.tar.gz` from the
GitHub release. Compare its SHA-256 with the matching entry in
[SHA256SUMS](https://github.com/cloudsigma/cgroupspy/releases/download/v1.0.0/SHA256SUMS) before running
`python -m pip install ./cgroupspy-1.0.0-py2.py3-none-any.whl` or
`python -m pip install ./cgroupspy-1.0.0.tar.gz`.

Verify the installation from outside any source checkout:

```sh
python -m pip check
python -c 'import cgroupspy; print(cgroupspy.__version__)'  # 1.0.0
python -m cgroupspy --help
```

Inspect one VM on cgroup v1
---------------------------

Pass the exact path relative to the controller mounts to avoid scanning
unrelated slices. Replace the example with the raw directory spelling on your
host, preserving the literal backslashes. Use a trusted domain mapping to
confirm the identity; a name alone is not a UUID.

```python
import time
from cgroupspy.vm import VMTree

scope = r'machine.slice/machine-qemu\x2d42\x2dweb.scope'
with VMTree(version=1, v1_subtree=scope) as inventory:
    vm = inventory.get_vm_node('/' + scope)
    if vm is not None:
        before = vm.snapshot(fields=('cpu', 'vcpus'))
        time.sleep(1)
        delta = vm.snapshot(fields=('cpu', 'vcpus')).delta(before)
        print(delta['cpu_cores'])
        print(delta['vcpu_throttled_periods_pct'])
```

A vCPU can be throttled while the VM parent is not. Do not add their
percentages or treat `None` as zero. For cgroup v2, select a visible mount
or subtree with `root_path` and `version=2` instead of `v1_subtree`.
See the [VM inventory guide](docs/vm-inventory.md) for lookup and refresh.

Read a cgroup v2 subtree
-----------------------

```python
from cgroupspy.v2 import V2Tree

# Select an existing, namespace-visible cgroup v2 mount or subtree.
with V2Tree('/sys/fs/cgroup') as tree:
    print(tree.root.available_controllers)
    node = tree.get_node_by_path('/machine.slice')
    if node is not None and node.has_file('memory.current'):
        print(node.memory.current)  # bytes
    if node is not None and node.has_file('cpu.stat'):
        print(node.cpu.stat.get('usage_usec'))  # microseconds
```

The v2 default is read-only. Writing requires an explicitly selected delegated
subtree and both `writable=True` and `delegated=True`. The delegation flag is a
caller assertion, not proof of ownership or a privilege grant. Construction
does not create groups, enable controllers, or move processes.

For multi-guest diagnostics, use `python -m cgroupspy contention --samples 4 --json`
to compare three shared time intervals. Findings describe observed overlap,
not proof that one guest caused another guest's slowdown. Inventory and the
CLI do not apply resource changes. Review [policies](docs/policies.md) before
using any explicit manager or delegated write API.

Documentation:

* [Searchable documentation home](docs/index.md)
* [Operator and public API reference](docs/reference.md)
* [Recipes](docs/recipes.md)
* [Migration](docs/migration.md)
* [Troubleshooting](docs/troubleshooting.md)
* [Native cgroup v2 API and units](docs/cgroup-v2.md)
* [Mount discovery and the v1 tree API](docs/discovery-and-v1.md)
* [VM inventory](docs/vm-inventory.md), [metrics](docs/metrics.md), and [diagnostics/CLI](docs/diagnostics.md)
* [Events](docs/events.md), [topology](docs/topology.md), [exporters](docs/exporters.md), and [policies](docs/policies.md)
* [Compatibility and intentional input hardening](docs/compatibility.md)
* [Tests, distribution checks, and Linux integration](docs/testing.md)
* [Changelog](CHANGELOG.md)

The examples below describe the existing v1 API. Available controllers, VM
names, and displayed values depend on the host. Some legacy examples **write**
to cgroups. Use `read_only=True` for monitoring and do not run write examples
on managed groups.


Trees
-----
cgroupspy has a couple of ways to represent the cgroups filesystem

* As a tree - this is the most basic and generic way to represent them. You basically construct it from all
the directories in the cgroups root.

* A grouped tree - that has access to all cgroup partitions with the same name, on the same level. For example -
'machine' partition in memory, cpuset, cpus, etc cgroups. All these attributes are
accessed via machine.cpus, machine.cpuset, etc.

* A VMTree - a subclass of grouped tree with utilities for simple management of libvirt guests

Example usage
-------------
```python
#Import the trees module, which contains a tree representation of cgroups
>>> from cgroupspy import trees

# This is the most basic type of cgroup tree. It models the filesystem.
>>> t = trees.Tree()

# It has a root which is of type Node
>>> t.root
<Node />

# And the root has children
>>> print(t.root.children)
[<Node /hugetlb>, <Node /net_prio>, <Node /perf_event>, <Node /blkio>, <Node /net_cls>, <Node /freezer>, <Node /devices>, <Node /memory>, <Node /cpuacct>, <Node /cpu>, <Node /cpuset>, <Node /systemd>, <Node /cgmanager>]

# You can for example get the cpuset
>>> cset = t.get_node_by_path('/cpuset/')
>>> cset
<Node /cpuset>

# The controller used for this cgroup is a CpuSetController
>>> cset.controller
<cgroupspy.controllers.CpuSetController object at 0x7f63a3843050>

# Which can for example show you the cpu pinning
>>> cset.controller.cpus
set([0, 1])

# You can create a cgroup
>>> test = cset.create_cgroup('test')
<Node /cpuset/test>

# See its cpu restrictions
>>> test.controller.cpus
set([0, 1])

# And change them
>>> test.controller.cpus = [1]

# The tasks in this cgroup are now restricted to cpu 1
>>> test.controller.cpus
set([1])
```

Another example with the VMTree - for managing libvirt guests

```python
>>> from cgroupspy.trees import VMTree
>>> vmt = VMTree(read_only=True)
>>> print(vmt.vms)
{u'1ce10f47-fb4e-4b6a-8ee6-ba34940cdda7.libvirt-qemu': <NodeVM 1ce10f47-fb4e-4b6a-8ee6-ba34940cdda7.libvirt-qemu>,
 u'3d5013b9-93ed-4ef1-b518-a2cea43f69ad.libvirt-qemu': <NodeVM 3d5013b9-93ed-4ef1-b518-a2cea43f69ad.libvirt-qemu>,
}

>>> vm = vmt.get_vm_node("1ce10f47-fb4e-4b6a-8ee6-ba34940cdda7")
>>> print(vm.cpu.shares)
1024
>>> print(vm.cpuset.cpus)
{0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15}
>>> print(vm.memory.limit_in_bytes)
25603080192
>>> print(vm.children)
[<NodeControlGroup vcpu1>,
 <NodeControlGroup vcpu0>,
 <NodeControlGroup emulator>]
>>> print(vm.path)
/machine/grey/1ce10f47-fb4e-4b6a-8ee6-ba34940cdda7.libvirt-qemu
>>> # Pinning is optional and should target an exact, unique vcpu1 child.
>>> vcpu1_matches = [child for child in vm.children if child.name == 'vcpu1']
>>> if len(vcpu1_matches) != 1:
...     raise ValueError('expected exactly one vcpu1 child')
>>> vcpu1 = vcpu1_matches[0]
>>> print(vcpu1.cpuset.cpus)
{1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15}

# Example above only reads. Any source-only policy API does not manage this
# legacy VMTree node; coordinate VM changes with libvirt/systemd.
```

`NodeVM.children` is not ordered by role and can include the emulator thread;
do not select a vCPU with `children[0]`. The legacy v1 tree keeps its
dictionary-shaped `vms` property and historical `get_vm_node()` key selection.
Use `get_vm_nodes(name)` to inspect collisions, or
`get_vm_node(name, strict=True)` to reject ambiguity. Exact `raw_path` values
retain nested scope/slice and partition components. For new read-only inventory
code, `cgroupspy.vm.VMTree.discover()` returns records with
`vcpus_by_id`, `iothreads_by_id`, `emulator`, and the native node in `.node`.
Names are not UUIDs; a UUID is populated only by an explicitly supplied
resolver.

Use `vm.vcpus_by_id[1]` (or the desired numeric ID) rather than relying on
the position of a vCPU in `vm.vcpus` or `vm.children`; child order is not an
identity. For process membership, `.procs` exposes the PIDs read from a cgroup.
Appending a PID to that returned collection only changes the local snapshot;
it does not attach the process. On a writable, caller-owned hierarchy use `attach_process(pid)` for a process
or `attach_thread(tid)` for a thread. Do not move guests managed by libvirt.

License
-------
new BSD licence


