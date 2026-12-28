import json
import os
import tempfile
import unittest
import shutil

from cgroupspy.topology import Topology
from cgroupspy.units import parse_bytes, parse_rate, parse_cpu, format_bytes


class TopologyTests(unittest.TestCase):
    def fixture(self):
        root = tempfile.mkdtemp(prefix='topology-')
        self.addCleanup(shutil.rmtree, root)
        values = {
            'cpu/online': '0-2', 'cpu/offline': '3',
            'cpu/cpu0/topology/thread_siblings_list': '0,2',
            'cpu/cpu1/topology/thread_siblings_list': '1',
            'cpu/cpu2/topology/thread_siblings_list': '0,2',
            'node/node0/cpulist': '0-1', 'node/node0/meminfo': 'Node 0 MemTotal: 1024 kB',
            'hugepages/hugepages-2048kB/nr_hugepages': '8',
            'hugepages/hugepages-2048kB/free_hugepages': '6'}
        os.makedirs(os.path.join(root, 'node', 'node0'))
        os.makedirs(os.path.join(root, 'cpu', 'cpu0', 'topology'))
        os.makedirs(os.path.join(root, 'cpu', 'cpu1', 'topology'))
        os.makedirs(os.path.join(root, 'cpu', 'cpu2', 'topology'))
        os.makedirs(os.path.join(root, 'hugepages', 'hugepages-2048kB'))
        def reader(path):
            rel = os.path.relpath(path, root)
            if rel not in values:
                raise IOError('missing')
            return values[rel]
        return root, reader

    def test_injected_sysfs_and_json(self):
        root, reader = self.fixture()
        topo = Topology.discover(root, reader)
        self.assertEqual(topo.online_cpus, set([0, 1, 2]))
        self.assertEqual(topo.offline_cpus, set([3]))
        self.assertEqual(topo.siblings[2], set([0, 2]))
        self.assertEqual(topo.hugepages[2048 * 1024]['nr_hugepages'], 8)
        json.dumps(topo.to_dict())

    def test_cpu_and_numa_advisories_and_overlap(self):
        root, reader = self.fixture()
        topo = Topology(root, reader)
        vm1 = {'name': 'one', 'requested_cpus': '2-3', 'effective_cpus': '2', 'numa_mems': '1', 'effective_mems': '0'}
        vm2 = {'name': 'two', 'cpus': [2]}
        codes = set(x['code'] for x in topo.check(vm1))
        self.assertIn('offline_cpu_pinning', codes)
        self.assertIn('effective_cpu_mask_restricted', codes)
        self.assertIn('numa_mems_mismatch', codes)
        all_codes = set(x['code'] for x in topo.check_all([vm1, vm2]))
        self.assertIn('overlapping_cpu_placement', all_codes)
        json.dumps(topo.check_all([vm1, vm2]))

    def test_missing_files_and_inherited_mask(self):
        topo = Topology('/not/present', lambda path: (_ for _ in ()).throw(IOError()))
        self.assertEqual(topo.online_cpus, set())
        self.assertEqual(topo.check({'name': 'inherited'}), [])
        self.assertEqual(topo.check({'effective_cpus': ''})[0]['code'], 'empty_effective_cpu_mask')
        self.assertEqual(topo.check({'requested_cpus': '1'})[0:1], [])

    def test_native_v2_masks_and_explicit_vcpu_overlap(self):
        class Cpuset(object):
            cpus = set([1, 9])
            cpus_effective = set([1])
            mems = set([0])
            mems_effective = set([0])
        class Node(object):
            cpuset = Cpuset()
        class VM(object):
            name = 'native'
            node = Node()
            vcpus_by_id = {0: Node()}
            iothreads_by_id = {}
            emulator = None
        class Pinned(object):
            cpuset = Cpuset()
            cpuset.cpus = set([1])
        VM.vcpus_by_id = {0: Pinned()}
        topo = Topology('/not/present', lambda path: (_ for _ in ()).throw(IOError()))
        codes = [f['code'] for f in topo.check(VM())]
        self.assertIn('effective_cpu_mask_restricted', codes)
        overlaps = topo.check_all([VM(), VM()])
        self.assertTrue(any(f['code'] == 'overlapping_cpu_placement' for f in overlaps))


class UnitsTests(unittest.TestCase):
    def test_conversions(self):
        self.assertEqual(parse_bytes('1.5 KiB'), 1536)
        self.assertEqual(parse_bytes('2 kB'), 2000)
        self.assertEqual(parse_bytes('9007199254740993B'), 9007199254740993)
        self.assertEqual(parse_rate('8 bps'), 1)
        self.assertEqual(parse_cpu('250m'), 0.25)
        self.assertEqual(parse_cpu('150%'), 1.5)
        self.assertEqual(format_bytes(1536), '1.50 KiB')

    def test_reject_invalid_or_ambiguous(self):
        for func, value in ((parse_bytes, True), (parse_bytes, -1), (parse_bytes, '1 KB'),
                            (parse_bytes, '1.1 B'), (parse_rate, '4 MB'),
                            (parse_cpu, '2'), (parse_cpu, '-1 core'), (parse_cpu, True),
                            (parse_rate, float('nan')), (parse_rate, float('inf'))):
            self.assertRaises((TypeError, ValueError), func, value)


if __name__ == '__main__':
    unittest.main()
