# Declarative resource policies (cgroup v2)

`cgroupspy.policies.ResourcePolicy` validates a sparse desired configuration and
creates an inspectable plan. Omitted arguments do not change a setting. The
literal string `max` explicitly requests unlimited for memory/pids and I/O
ceilings. CPU cores are converted to `cpu.max` quota using the period currently
reported by the target; `cpu_cores=2` means two cores, not a percent. The
resulting quota must be an integer of at least 1000 usec. The sparse I/O form
requires one major:minor device, and `read_bps='max'` is accepted explicitly.
Memory strings accept the exact IEC/SI units supported by `cgroupspy.units`
(`GiB` is binary, `GB` decimal). Rates use byte/s strings such as `MiB/s`; bare
numeric rates mean B/s. I/O settings apply to one explicit major:minor `device`.

```python
policy = ResourcePolicy(cpu_cores=4, memory_high='14GiB',
                        memory_max='16GiB', device='8:0', read_iops=5000)
plan = policy.plan(native_v2_node)
print(plan.to_dict())
result = plan.apply(ownership_confirmed=True)
```

Planning and `diff()` are read-only. Inventory VM records are always
inspection-only. Direct apply accepts only explicitly writable delegated v2
nodes and refuses known systemd/libvirt-managed paths. No controllers are
enabled, processes migrated, or manager interfaces bypassed. It is
non-transactional; `ApplyError` reports completed fields and failed field,
without rollback. Re-plan after changes. Limits below current memory usage can
trigger reclaim or OOM. `memory.high` is a watermark, not a hard cap. These
policy APIs are unreleased source-tree functionality, not part of PyPI 0.3.1.

## Manager-native runtime coordination

Use explicit adapters in `cgroupspy.managers` to coordinate through an owner;
these never fall back to cgroup-file writes and do not persist configuration.
Optional manager bindings are lazy: importing cgroupspy does not import libvirt
or D-Bus libraries.

### Libvirt

Inject an already-open, writable libvirt domain object and the exact trusted
UUID. The adapter verifies UUID and active domain ID at plan/apply preflight.
Only total-domain `cpu_cores` is supported, using libvirt's live scheduler
parameters `global_quota` and `global_period` (formatdomain support from
libvirt 1.3.3). The requested total quota is checked for exact representability
at the domain's current period; the setter sends only `{'global_quota': ...}`
and period changes invalidate the plan. Per-vCPU quotas are never substituted.
Memory is rejected because `setMemoryFlags` changes the balloon target, not a
hard memory maximum. The runtime quota does not change domain XML or survive restart.

```python
from cgroupspy.managers import LibvirtManager
from cgroupspy.policies import ResourcePolicy
adapter = LibvirtManager(domain, expected_uuid='exact-domain-uuid')
plan = adapter.plan(ResourcePolicy(cpu_cores=0.75))
print(plan.to_dict())
result = plan.apply(ownership_confirmed=True)
```

### systemd

Inject systemd's Manager D-Bus object and a Properties proxy bound to the
object path returned by `Manager.GetUnit`. The adapter accepts only service or
scope units, calls `Properties.GetAll(interface)` with one interface argument,
and requires exact `Id`, active state, and the 16-byte `InvocationID` (accepted
as bytes/byte-array or canonical hex). It uses
`Manager.SetUnitProperties(unit, True, [(name, dbus.UInt64(value))])`; `True`
means runtime-only. A `uint64_factory` injection may be used for tests. It supports `cpu_cores` as quota per second via
`CPUQuotaPerSecUSec`, and `memory_max` via `MemoryMax` on the unit's Service or
Scope interface. The CPU value is a number of cores: `0.75` becomes 750,000
microseconds of quota per second (750m), not 75,000; this is a core
quantity, not a percent-form input. Quotas
must map exactly to integer microseconds per second. Memory is an exact byte
count (or supported size string). systemd's `UINT64_MAX` is the unlimited
sentinel, so finite manager limits must be strictly below it. Unsupported unit
kinds, fields, unsigned-range violations, and unlimited requests are refused.

```python
from cgroupspy.managers import SystemdManager
from cgroupspy.policies import ResourcePolicy
adapter = SystemdManager(manager_dbus, properties_dbus,
                         'worker.service', expected_invocation_id)
plan = adapter.plan(ResourcePolicy(cpu_cores=0.75))
print(plan.to_dict())
result = plan.apply(ownership_confirmed=True)
```

Both plans are dry-run until applied. Apply requires literal `True` ownership
confirmation, repeats target identity and value preflight, avoids redundant
writes, and reads back each change. `ApplyError.completed` identifies completed
fields and `failed_field` identifies the failure; manager APIs are not
transactional and earlier runtime changes are not rolled back. Permissions,
manager policy, races after preflight, unsupported properties, and readback
failure remain possible. Adapters do not discover credentials, connect to
daemons, modify units/domains, or constitute an authorization boundary. Use
only on workloads whose manager ownership and operational impact you control.
The requested manager values are sparse; omitted settings are untouched.
Manager writes are not atomic: multi-field systemd application can leave earlier
fields changed when a later field fails. Re-plan and inspect before retrying.
