import sys
import unittest
from cgroupspy.policies import ResourcePolicy, PolicyError, ApplyError
from cgroupspy.managers import LibvirtManager, SystemdManager


class Domain(object):
    def __init__(self): self.uuid, self.ident, self.active, self.params = 'guest-uuid', 42, True, {'global_quota':-1, 'global_period':100000}
    def UUIDString(self): return self.uuid
    def isActive(self): return self.active
    def ID(self): return self.ident
    def schedulerParametersFlags(self, flags): return dict(self.params)
    def setSchedulerParametersFlags(self, params, flags): self.asserted = (dict(params), flags); self.params.update(params)


class Manager(object):
    def __init__(self):
        self.props = {'Id':'worker.service', 'InvocationID':bytearray(range(16)), 'ActiveState':'active', 'CPUQuotaPerSecUSec':2000000, 'MemoryMax':1073741824}
        self.calls = []
    def GetUnit(self, unit): return '/unit/1'
    def SetUnitProperties(self, unit, runtime, values):
        self.calls.append((unit, runtime, values))
        for key, value in values: self.props[key] = int(value)


class Properties(object):
    def __init__(self, manager): self.manager = manager; self.interfaces = []
    def GetAll(self, interface): self.interfaces.append(interface); return dict(self.manager.props)


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.api = type('LibvirtAPI', (object,), {'VIR_DOMAIN_AFFECT_LIVE':1})()
        self.old_libvirt = sys.modules.get('libvirt'); sys.modules['libvirt'] = self.api
    def tearDown(self):
        if self.old_libvirt is None: del sys.modules['libvirt']
        else: sys.modules['libvirt'] = self.old_libvirt

    def test_libvirt_total_quota_from_unlimited_and_quota_only_write(self):
        domain = Domain(); adapter = LibvirtManager(domain, 'guest-uuid')
        plan = adapter.plan(ResourcePolicy(cpu_cores=1.5))
        self.assertEqual(plan.diff()[0]['desired'], (150000, 100000))
        self.assertEqual(plan.apply(True)['status'], 'applied')
        self.assertEqual(domain.asserted[0], {'global_quota':150000})
        self.assertEqual(domain.params['global_period'], 100000)
        self.assertEqual(adapter.plan(ResourcePolicy(cpu_cores=1.5)).diff(), [])

    def test_libvirt_period_drift_replacement_inactive_and_unsupported(self):
        domain = Domain(); adapter = LibvirtManager(domain, 'guest-uuid')
        plan = adapter.plan(ResourcePolicy(cpu_cores=1))
        domain.params['global_period'] = 200000
        with self.assertRaises(PolicyError): plan.apply(True)
        domain.params['global_period'] = 100000; domain.active = False
        with self.assertRaises(PolicyError): adapter.plan(ResourcePolicy(cpu_cores=1))
        domain.active = True; domain.ident = -1
        with self.assertRaises(PolicyError): adapter.plan(ResourcePolicy(cpu_cores=1))
        domain.ident = 42; domain.params = {'vcpu_quota':100000, 'vcpu_period':100000}
        with self.assertRaises(PolicyError): adapter.plan(ResourcePolicy(cpu_cores=1))
        with self.assertRaises(PolicyError): adapter.plan(ResourcePolicy(memory_max=1024))

    def test_systemd_runtime_and_bytes_id(self):
        manager = Manager(); props = Properties(manager)
        adapter = SystemdManager(manager, props, 'worker.service', bytearray(range(16)), uint64_factory=int)
        plan = adapter.plan(ResourcePolicy(cpu_cores=1.5, memory_max=536870912))
        self.assertEqual(plan.apply(True)['status'], 'applied')
        self.assertTrue(all(call[1] is True for call in manager.calls))
        self.assertEqual(manager.props['CPUQuotaPerSecUSec'], 1500000)
        self.assertIn('org.freedesktop.systemd1.Service', props.interfaces)
        self.assertEqual(adapter.plan(ResourcePolicy(cpu_cores=1.5, memory_max=536870912)).diff(), [])

    def test_systemd_identity_replacement_drift_and_partial_failure(self):
        manager = Manager(); props = Properties(manager)
        adapter = SystemdManager(manager, props, 'worker.service', bytearray(range(16)), uint64_factory=int)
        plan = adapter.plan(ResourcePolicy(memory_max=1000)); manager.props['InvocationID'] = bytearray(range(1,17))
        with self.assertRaises(PolicyError): plan.apply(True)
        manager.props['InvocationID'] = bytearray(range(16)); plan = adapter.plan(ResourcePolicy(memory_max=1000))
        manager.props['MemoryMax'] = 999
        with self.assertRaises(PolicyError): plan.apply(True)
        plan = adapter.plan(ResourcePolicy(cpu_cores=1, memory_max=1000))
        original = adapter._manager_apply
        def fail(field, value):
            if field == 'memory_max': raise IOError('denied')
            original(field, value)
        adapter._manager_apply = fail
        with self.assertRaises(ApplyError) as caught: plan.apply(True)
        self.assertEqual(caught.exception.completed, ('cpu_cores',)); self.assertEqual(caught.exception.failed_field, 'memory_max')

    def test_systemd_unit_type_and_invocation_validation(self):
        manager = Manager(); props = Properties(manager)
        with self.assertRaises(PolicyError): SystemdManager(manager, props, 'worker.timer', bytearray(range(16)), uint64_factory=int)
        with self.assertRaises(PolicyError): SystemdManager(manager, props, 'worker.service', 'bad-id', uint64_factory=int)
        manager.props['ActiveState'] = 'inactive'
        with self.assertRaises(PolicyError): SystemdManager(manager, props, 'worker.service', bytearray(range(16)), uint64_factory=int).plan(ResourcePolicy(cpu_cores=1))
        manager.props['ActiveState'] = 'active'; manager.props['Id'] = 'job.scope'
        props = Properties(manager); adapter = SystemdManager(manager, props, 'job.scope', bytearray(range(16)), uint64_factory=int)
        adapter.plan(ResourcePolicy(cpu_cores=1))
        self.assertIn('org.freedesktop.systemd1.Scope', props.interfaces)


if __name__ == '__main__': unittest.main()
