import sys
import types
import unittest
from decimal import Decimal

from cgroupspy.policies import ResourcePolicy, PolicyError, ApplyError
from cgroupspy.managers import LibvirtManager, SystemdManager


class Domain(object):
    def __init__(self): self.uuid, self.ident, self.memory = 'guest-uuid', 42, 8192
    def UUIDString(self): return self.uuid
    def ID(self): return self.ident
    def maxMemory(self): return self.memory
    def setMemoryFlags(self, kib, flags): self.memory = kib


class Manager(object):
    def __init__(self):
        self.props = {'Id':'worker.service', 'InvocationID':'invoke-1', 'ActiveState':'active',
                      'CPUQuotaPerSecUSec':2000000, 'MemoryMax':1073741824}
        self.calls = []
    def GetUnit(self, unit): return '/unit/1'
    def SetUnitProperties(self, unit, runtime, values):
        self.calls.append((unit, runtime, values))
        for key, value in values: self.props[key] = value


class Properties(object):
    def __init__(self, manager): self.manager = manager
    def GetAll(self, path, interface): return dict(self.manager.props)


class ManagerTests(unittest.TestCase):
    def test_libvirt_memory_runtime_and_identity(self):
        domain = Domain()
        api = type('LibvirtAPI', (object,), {'VIR_DOMAIN_AFFECT_LIVE': 1})()
        old = sys.modules.get('libvirt')
        sys.modules['libvirt'] = api
        try:
            plan = LibvirtManager(domain, 'guest-uuid').plan(ResourcePolicy(memory_max=4096 * 1024))
            self.assertEqual(plan.diff()[0]['desired'], 4194304)
            with self.assertRaises(PolicyError): plan.apply()
            self.assertEqual(plan.apply(True)['status'], 'applied')
            self.assertEqual(domain.memory, 4096)
            self.assertEqual(LibvirtManager(domain, 'guest-uuid').plan(ResourcePolicy(memory_max=4096 * 1024)).diff(), [])
            stale = LibvirtManager(domain, 'guest-uuid').plan(ResourcePolicy(memory_max=2048 * 1024))
            domain.uuid = 'replacement'
            with self.assertRaises(PolicyError): stale.apply(True)
        finally:
            if old is None: del sys.modules['libvirt']
            else: sys.modules['libvirt'] = old

    def test_libvirt_rejects_cpu_not_per_vcpu(self):
        with self.assertRaises(PolicyError): LibvirtManager(Domain(), 'guest-uuid').plan(ResourcePolicy(cpu_cores=2))

    def test_systemd_runtime_cpu_and_memory(self):
        manager = Manager()
        plan = SystemdManager(manager, Properties(manager), 'worker.service', 'invoke-1').plan(
            ResourcePolicy(cpu_cores=Decimal('1.5'), memory_max=536870912))
        self.assertEqual(len(plan.diff()), 2)
        self.assertEqual(plan.apply(True)['status'], 'applied')
        self.assertTrue(all(call[1] is True for call in manager.calls))
        self.assertEqual(manager.props['CPUQuotaPerSecUSec'], 1500000)
        self.assertEqual(manager.props['MemoryMax'], 536870912)
        self.assertEqual(SystemdManager(manager, Properties(manager), 'worker.service', 'invoke-1').plan(
            ResourcePolicy(cpu_cores=Decimal('1.5'), memory_max=536870912)).diff(), [])

    def test_wrong_unit_replacement_permission_and_unsupported(self):
        manager = Manager()
        adapter = SystemdManager(manager, Properties(manager), 'worker.service', 'invoke-1')
        with self.assertRaises(PolicyError): adapter.plan(ResourcePolicy(memory_high=100))
        plan = adapter.plan(ResourcePolicy(memory_max=1024))
        manager.props['InvocationID'] = 'new-invocation'
        with self.assertRaises(PolicyError): plan.apply(True)
        manager.props['InvocationID'] = 'invoke-1'
        manager.props['Id'] = 'other.service'
        with self.assertRaises(PolicyError): adapter.plan(ResourcePolicy(memory_max=2048))

    def test_property_drift_and_partial_failure(self):
        manager = Manager()
        adapter = SystemdManager(manager, Properties(manager), 'worker.service', 'invoke-1')
        plan = adapter.plan(ResourcePolicy(cpu_cores=1, memory_max=1000))
        manager.props['MemoryMax'] = 999
        with self.assertRaises(PolicyError): plan.apply(True)
        plan = adapter.plan(ResourcePolicy(cpu_cores=1, memory_max=1000))
        original = adapter._manager_apply
        def fail(field, value):
            if field == 'memory_max': raise IOError('denied')
            original(field, value)
        adapter._manager_apply = fail
        with self.assertRaises(ApplyError) as caught: plan.apply(True)
        self.assertEqual(caught.exception.completed, ('cpu_cores',))
        self.assertEqual(caught.exception.failed_field, 'memory_max')

    def test_inactive_is_rejected(self):
        manager = Manager(); manager.props['ActiveState'] = 'inactive'
        with self.assertRaises(PolicyError): SystemdManager(manager, Properties(manager), 'worker.service', 'invoke-1').plan(ResourcePolicy(cpu_cores=1))


if __name__ == '__main__': unittest.main()
