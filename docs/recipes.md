# Recipes

These examples target the 1.0.0 API. They only read cgroup state unless specifically labelled **write**.

## Verify visibility, then list guests

```sh
python -m cgroupspy doctor --json
python -m cgroupspy --root /sys/fs/cgroup --cgroup-version 2 list --json
```

If the hierarchy is mounted elsewhere in the current namespace, pass that visible root. Avoid assuming `/sys/fs/cgroup` is the host root inside a container.

## Resolve one VM without guessing

```python
from cgroupspy.vm import VMTree
from cgroupspy.metrics import snapshot

with VMTree.discover('/sys/fs/cgroup', version=2) as inventory:
    matches = inventory.get_vm_nodes('guest-name')
    if len(matches) != 1:
        raise RuntimeError('use a verified UUID or exact raw_path to disambiguate')
    vm = matches[0]
    print(vm.name, vm.uuid, vm.raw_path)
    sample = snapshot(vm, fields=('cpu', 'memory', 'io'))
    print(sample.to_dict())
```

The UUID can be `None`; cgroup naming is not proof of guest identity. Never select a VM by child position. Use `vcpus_by_id[vcpu_number]` and `iothreads_by_id[thread_number]`.

## Measure an interval

```python
import time
from cgroupspy.vm import VMTree
from cgroupspy.metrics import snapshot

with VMTree.discover('/sys/fs/cgroup', version=2) as inventory:
    matches = inventory.get_vm_nodes('guest-name')
    if len(matches) != 1:
        raise RuntimeError('select one verified UUID or exact raw_path')
    vm = matches[0]
    before = snapshot(vm, fields=('cpu', 'memory', 'pressure', 'io', 'vcpus'))
    time.sleep(1.0)
    after = snapshot(vm, fields=('cpu', 'memory', 'pressure', 'io', 'vcpus'))
    print(after.delta(before))
```

A replacement, counter reset, denied file, or absent baseline produces unavailable values, not fabricated zero rates. The sampler does not recurse into descendants; aggregate scope counters are not summed with children.

## Watch available events

```python
from cgroupspy.events import watch
from cgroupspy.vm import VMTree

with VMTree.discover('/sys/fs/cgroup', version=2) as inventory:
    vm = inventory.get_vm_node('guest-name')
    if vm is None:
        raise RuntimeError('guest not found')
    with watch(vm, timeout=1.0) as watcher:
        event = watcher.poll(timeout=2.0)
        if event is not None:
            print(event.to_dict())
```

Without `psi`, this observes available event files without registering a trigger. PSI trigger registration is an explicit write: it requires a separately owned writable, delegated v2 subtree, not a read-only VM inventory node. Always close the context; event availability varies with kernel and permissions. See [events](events.md).

## CLI one-shot and repeat

```sh
python -m cgroupspy --vm 'guest-name' inspect --json
python -m cgroupspy --vm 'guest-name' diagnose --interval 1 --json
python -m cgroupspy --vm 'guest-name' top --interval 1
python -m cgroupspy --vm 'guest-name' top --interval 1 --repeat 5
```

`top` is finite by default. Repeating refreshes inventory, and disappearing guests can be skipped. Ambiguous names fail; use exact raw path or verified UUID. `--libvirt` opts into a read-only system connection; it is never automatic.

## Plan before applying a policy

**Planning only; no write:**

```python
from cgroupspy.policies import ResourcePolicy
from cgroupspy.v2 import V2Tree

# Replace with a separately verified, caller-owned delegated subtree path.
with V2Tree('/sys/fs/cgroup/my-delegated.slice',
            writable=True, delegated=True) as tree:
    node = tree.root
    plan = ResourcePolicy(cpu_cores=2, memory_max='4GiB').plan(node)
    print(plan.diff())  # dry-run only; no apply
```

Inventory VM records are inspection-only and become stale when their inventory closes. They cannot be used as apply targets. This recipe is planning only. To apply, open the explicitly owned delegated native v2 node using `V2Tree(path, writable=True, delegated=True)`, make a new plan against that node, review it, and explicitly confirm ownership. Never use a libvirt/systemd-managed scope. Writes can partially complete; inspect the result/error and read back actual kernel state. There is no assumed atomicity or automatic rollback. See [policies](policies.md).

## Export locally

The standalone Prometheus listener only permits loopback hosts. `python -m cgroupspy.exporters --root /sys/fs/cgroup --once` emits text without serving; configure an external scraper deliberately. Do not expose a listener publicly or place guest names/paths in custom labels. See [exporters](exporters.md).
