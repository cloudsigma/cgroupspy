# cgroupspy

cgroupspy represents Linux control groups (cgroups) and provides VM-aware inventory and resource observations. It supports the legacy cgroup v1 APIs and native cgroup v2 APIs. Actual data depends on the hierarchy visible to the process, mounted controllers, kernel version, permissions, and VM manager layout.

## Published package versus this source tree

PyPI **cgroupspy 0.3.1** is the published package. Its public baseline includes the legacy v1 tree APIs, read-only native v2 access, and mount discovery described by the [release changelog](https://github.com/cloudsigma/cgroupspy/blob/master/CHANGELOG.md#031). New VM inventory, metrics, diagnostics/CLI, events, topology, units, exporters, and policy modules in a development checkout are **unreleased source-tree work**; do not assume they are present in the 0.3.1 wheel. Their availability also depends on the integration and packaging state of the checkout. No release or publication is implied by these docs.

The core library has no runtime dependencies. It supports Python 2.7 and Python 3.6+ according to package metadata. Linux is required to access real cgroups; fixture-based logic can be tested elsewhere. Optional exporters and integrations have their own dependencies and are imported lazily.

## Safe first steps

Start with a read-only v2 inspection:

```python
from cgroupspy.v2 import V2Tree

with V2Tree('/sys/fs/cgroup') as tree:
    node = tree.get_node_by_path('/machine.slice')
    if node is not None and node.has_file('memory.current'):
        print(node.memory.current)  # bytes
```

For VM-aware read-only inventory in a source checkout, see [recipes](recipes.md) and [VM inventory](vm-inventory.md). Choose explicit `root_path` and hierarchy version when running in containers or namespaces; visibility is the process's namespace view, not an implicit host-global view.

## Documentation map

- [Operator/API reference](reference.md): public modules, signatures, values, errors, availability, and units.
- [Installation](installation.md): published package versus source checkout, optional integrations, and docs build requirements.
- [Recipes](recipes.md): inspect one VM, sample counters, listen for events, and plan changes safely.
- [Migration](migration.md): move from legacy v1 and 0.3.1-era assumptions to additive APIs.
- [Troubleshooting](troubleshooting.md): discovery, permissions, unavailable fields, churn, and CLI errors.
- [Native v2 API](cgroup-v2.md) and [v1/discovery](discovery-and-v1.md).
- [VM inventory](vm-inventory.md), [metrics](metrics.md), [diagnostics and CLI](diagnostics.md), [topology/units](topology.md), [events](events.md), [exporters](exporters.md), and [resource policies](policies.md).

## Safety model

Inventory, sampling, diagnosis, topology checks, CLI collection, and exporters are read-only. Event watchers are read-only unless explicit PSI trigger registration is requested, which writes to the separately owned delegated subtree. Do not infer guest identity from a cgroup name. Resolve collisions by UUID or exact raw path. Do not interpret missing or denied observations as zero. Resource policy application and native v2 writes are explicit operations for caller-owned/delegated scopes only; they are not a way to override libvirt or systemd ownership. Read [troubleshooting](troubleshooting.md) and the detailed API docs before enabling any write path.

Build the searchable site with Python 3.8 or newer and the pinned docs tools from `requirements/docs.txt` in an isolated docs environment: `python -m mkdocs build --strict --config-file mkdocs.yml`. This is a local build recipe; no deployed site URL or publication is asserted.
