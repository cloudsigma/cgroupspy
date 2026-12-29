import sys
import unittest

from cgroupspy.managers import LibvirtManager, SystemdManager
from cgroupspy.policies import PolicyError, ResourcePolicy


class Domain(object):
    def UUIDString(self): return 'id'
    def isActive(self): return True
    def ID(self): return 7
    def schedulerParametersFlags(self, flags): return {'global_quota': -1, 'global_period': 50000}


class Props(object):
    def GetAll(self, interface):
        return {'Id': 'x.service', 'InvocationID': bytearray(range(16)),
                'ActiveState': 'active', 'CPUQuotaPerSecUSec': 0,
                'MemoryMax': 1000}


class Manager(object):
    def GetUnit(self, unit): return '/x'


class ManagerLimitTests(unittest.TestCase):
    def test_libvirt_sub_millisecond_quota_rejected_at_plan(self):
        adapter = LibvirtManager(Domain(), 'id')
        old = sys.modules.get('libvirt')
        sys.modules['libvirt'] = type('L', (), {'VIR_DOMAIN_AFFECT_LIVE': 1})()
        try:
            with self.assertRaises(PolicyError):
                adapter.plan(ResourcePolicy(cpu_cores='10m'))
        finally:
            if old is None:
                del sys.modules['libvirt']
            else:
                sys.modules['libvirt'] = old

    def test_systemd_unlimited_sentinel_is_not_finite_memory(self):
        adapter = SystemdManager(Manager(), Props(), 'x.service', bytearray(range(16)), int)
        with self.assertRaises(PolicyError):
            adapter.plan(ResourcePolicy(memory_max=18446744073709551615))


if __name__ == '__main__': unittest.main()
