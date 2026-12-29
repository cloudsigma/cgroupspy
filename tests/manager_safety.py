"""Offline safety checks for manager qualification and adapters."""
import os
import unittest
import unittest.mock as mock

from cgroupspy.managers import LibvirtManager, SystemdManager
from cgroupspy.policies import ResourcePolicy


class Domain(object):
    def __init__(self):
        self.params = {'global_quota': -1, 'global_period': 100000}
        self.writes = []
    def UUIDString(self): return 'test-id'
    def isActive(self): return True
    def ID(self): return 12
    def schedulerParametersFlags(self, flags):
        if flags != 1: raise AssertionError('live flag required')
        return dict(self.params)
    def setSchedulerParametersFlags(self, values, flags):
        self.writes.append((dict(values), flags)); self.params.update(values)


class Manager(object):
    def __init__(self):
        self.props = {'Id':'job.service', 'InvocationID':bytearray(range(16)),
                      'ActiveState':'active', 'CPUQuotaPerSecUSec':2000000,
                      'MemoryMax':4096}
        self.writes = []
    def GetUnit(self, unit): return '/job'
    def SetUnitProperties(self, unit, runtime, values):
        self.writes.append((unit, runtime, values))
        for key, value in values: self.props[key] = int(value)


class Properties(object):
    def __init__(self, manager): self.manager = manager
    def GetAll(self, interface): return dict(self.manager.props)


class ManagerSafetyTests(unittest.TestCase):
    def test_libvirt_live_cpu_exact_sparse_plan_apply_and_noop(self):
        domain = Domain()
        with mock.patch.dict('sys.modules', {'libvirt': type('L', (), {'VIR_DOMAIN_AFFECT_LIVE': 1})()}):
            adapter = LibvirtManager(domain, 'test-id')
            plan = adapter.plan(ResourcePolicy(cpu_cores='750m'))
            self.assertEqual(plan.diff()[0]['desired'], (75000, 100000))
            self.assertEqual(domain.writes, [])
            self.assertEqual(plan.apply(True)['status'], 'applied')
            self.assertEqual(domain.writes, [({'global_quota':75000}, 1)])
            self.assertEqual(adapter.plan(ResourcePolicy(cpu_cores='750m')).apply(True)['status'], 'no-op')

    def test_systemd_sparse_runtime_cpu_exact_and_noop(self):
        manager = Manager()
        adapter = SystemdManager(manager, Properties(manager), 'job.service',
                                 bytearray(range(16)), int)
        plan = adapter.plan(ResourcePolicy(cpu_cores='750m'))
        self.assertEqual(plan.diff()[0]['desired'], 750000)
        self.assertEqual(manager.writes, [])
        self.assertEqual(plan.apply(True)['status'], 'applied')
        self.assertEqual(manager.writes[0][0:2], ('job.service', True))
        self.assertEqual(manager.props['CPUQuotaPerSecUSec'], 750000)
        self.assertEqual(adapter.plan(ResourcePolicy(cpu_cores='750m')).apply(True)['status'], 'no-op')

    def test_collection_requires_both_exact_unit_and_process_gone(self):
        from tests.manager_qualification import _unit_collected
        manager = mock.Mock()
        unit = 'cgq-test.service'
        manager.ListUnits.return_value = [(unit,)]
        with mock.patch('os.path.exists', return_value=False) as exists:
            self.assertFalse(_unit_collected(manager, unit, 1234))
            manager.ListUnits.return_value = [('other.service',)]
            self.assertTrue(_unit_collected(manager, unit, 1234))
            exists.assert_called_with('/proc/1234')
            exists.return_value = True
            self.assertFalse(_unit_collected(manager, unit, 1234))
        manager.ListUnits.side_effect = RuntimeError('D-Bus unavailable')
        with self.assertRaises(RuntimeError):
            _unit_collected(manager, unit, 1234)
        manager.StopUnit.assert_not_called()

    def test_live_gate_refuses_non_hosted_or_non_opted_context(self):
        from tests import manager_qualification
        for env in ({}, {'CGROUPSPY_RUN_GUEST_QUALIFICATION':'1'}):
            with mock.patch.dict(os.environ, env, clear=True):
                with self.assertRaises(manager_qualification.QualificationError):
                    manager_qualification._require_environment()


if __name__ == '__main__': unittest.main()
