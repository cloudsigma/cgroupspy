import errno
import math
import os
import tempfile
import unittest
import shutil

from cgroupspy.controllers import CpuController
from cgroupspy.v2 import V2Tree


class ControlExtensionsTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='cgroupspy-controls-')
        for filename, data in (
                ('cgroup.controllers', 'cpu memory io\n'),
                ('cgroup.procs', ''), ('cgroup.threads', ''), ('tasks', ''),
                ('cgroup.events', 'populated 0\nfrozen 0\n'),
                ('cgroup.freeze', '0\n'), ('cpu.max', '2000 100000\n'),
                ('cpu.max.burst', '0\n'), ('memory.peak', '10\n'),
                ('memory.swap.peak', '2\n'), ('memory.swap.events', 'high 0\n'),
                ('memory.numa_stat', 'anon N0=1 N1=2\n'), ('io.max', ''),
                ('io.weight', 'default 100\n'),
                ('hugetlb.2048kB.current', '1\n'),
                ('hugetlb.2048kB.max', 'max\n'),
                ('hugetlb.2048kB.events', 'max 0\n')):
            with open(os.path.join(self.root, filename), 'w') as stream:
                stream.write(data)
        self.addCleanup(shutil.rmtree, self.root)
        self.tree = V2Tree(self.root, writable=True, delegated=True)
        self.addCleanup(self.tree.close)

    def read(self, filename):
        with open(os.path.join(self.root, filename)) as stream:
            return stream.read()

    def test_typed_reads_quota_single_command_and_minimum(self):
        node = self.tree.root
        self.assertEqual(node.cpu.max_burst, 0)
        self.assertEqual(node.memory.peak, 10)
        self.assertEqual(node.memory.swap_peak, 2)
        self.assertEqual(node.memory.swap_events, {'high': 0})
        self.assertEqual(node.memory.numa_stat['anon'], {'N0': 1, 'N1': 2})
        writes = []
        original = node.write_records
        def capture(filename, records):
            writes.append((filename, list(records)))
            if filename == 'cpu.max':
                quota, period = records[0], '100000'
                if quota == 'max':
                    pass
                with open(os.path.join(self.root, filename), 'w') as stream:
                    stream.write('{} {}\n'.format(quota, period))
                return None
            return original(filename, records)
        node.write_records = capture
        node.cpu.set_quota(3000)
        self.assertEqual(writes, [('cpu.max', ['3000'])])
        self.assertEqual(self.read('cpu.max'), '3000 100000\n')
        self.assertRaises(ValueError, node.cpu.set_quota, 999)
        self.assertRaises(ValueError, setattr, node.cpu, 'max', (999, 100000))
        self.assertRaises(ValueError, node.cpu.set_quota, True)
        node.cpu.set_quota(None)
        self.assertEqual(writes[-1], ('cpu.max', ['max']))

    def test_v2_membership_exact_commands_and_all_before_mutation(self):
        node = self.tree.root
        writes = []
        original = node.write_records
        def capture(filename, records):
            writes.append((filename, list(records)))
            return original(filename, records)
        node.write_records = capture
        for bad in ([123, True], [12.0], ['12'], '12'):
            self.assertRaises((TypeError, ValueError), node.attach_processes, bad)
        self.assertEqual(writes, [])
        node.attach_processes([12, 13])
        node.attach_threads([21, 22])
        self.assertEqual(writes, [('cgroup.procs', ['12', '13']),
                                  ('cgroup.threads', ['21', '22'])])

    def test_v1_membership_uses_native_process_and_thread_commands(self):
        class Node(object):
            full_path = self.root
            read_only = False
            def _assert_writable(self): pass
        controller = CpuController(Node())
        with open(os.path.join(self.root, 'tasks'), 'w') as stream: stream.write('')
        writes = []
        original = controller.set_property
        def capture(filename, value):
            writes.append((filename, value))
            return original(filename, value)
        controller.set_property = capture
        self.assertRaises((TypeError, ValueError), controller.attach_processes, [1, True])
        self.assertRaises((TypeError, ValueError), controller.attach_threads, [1, 2.0])
        for bad in ('1 2', [True], [0], [1.0]):
            self.assertRaises((TypeError, ValueError), controller.attach_processes, bad)
        self.assertEqual(writes, [])
        controller.attach_process(41)
        controller.attach_thread(42)
        self.assertEqual(writes, [('cgroup.procs', 41), ('tasks', 42)])

    def test_freeze_validation_timeout_and_missing_state(self):
        node = self.tree.root
        with self.assertRaises(OSError) as caught:
            node.freeze(timeout=0)
        self.assertEqual(caught.exception.errno, errno.ETIMEDOUT)
        self.assertEqual(self.read('cgroup.freeze'), '1\n')
        for invalid in (True, float('nan'), float('inf'), -1):
            self.assertRaises(ValueError, node.thaw, invalid)
        self.assertEqual(self.read('cgroup.freeze'), '1\n')
        with open(os.path.join(self.root, 'cgroup.events'), 'w') as stream:
            stream.write('populated 0\n')
        with self.assertRaises(OSError) as caught:
            node.thaw(timeout=0)
        self.assertEqual(caught.exception.errno, errno.ETIMEDOUT)

    def test_io_validation_reset_hugepages_and_partial_error_aliases(self):
        node = self.tree.root
        self.assertEqual(node.hugetlb.sizes, ('2048kB',))
        page = node.hugetlb['2048kB']
        self.assertEqual((page.current, page.max, page.events), (1, None, {'max': 0}))
        self.assertRaises(ValueError, node.io.set_max, '8:0', rbps=0)
        self.assertRaises(ValueError, node.io.set_max, '8:0', riops=True)
        node.io.reset_weight('8:0')
        self.assertEqual(self.read('io.weight'), '8:0 default\n')


if __name__ == '__main__':
    unittest.main()
