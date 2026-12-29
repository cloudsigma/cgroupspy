import os
import shutil
import tempfile
import unittest

from cgroupspy import events


class ObservationEventsTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='cgroupspy-v1-watch-')
        self.addCleanup(shutil.rmtree, self.root)
        self.path = os.path.join(self.root, 'memory', 'machine.slice', 'guest.libvirt-qemu')
        os.makedirs(self.path)
        from cgroupspy.vm import VMTree
        self.inventory = VMTree.discover(self.root, version=1)
        self.addCleanup(self.inventory.close)
        self.vm = self.inventory.get_vm_node('guest')
        self.put('memory.failcnt', '3\n')
        self.put('memory.oom_control', 'under_oom 0\noom_kill_disable 0\n')

    def put(self, name, value):
        with open(os.path.join(self.path, name), 'w') as stream:
            stream.write(value)

    def test_opt_in_failcnt_and_under_oom_are_not_kills(self):
        watcher = events.watch_v1(self.vm, timeout=0.01)
        self.addCleanup(watcher.close)
        self.put('memory.failcnt', '7\n')
        result = watcher.poll(0)
        self.assertEqual(result.type, 'memory')
        self.assertEqual(result.to_dict()['changes']['memory.failcnt']['value'], 7)
        self.assertNotIn('memory.oom_kill', result.to_dict()['changes'])
        self.put('memory.oom_control', 'under_oom 1\noom_kill_disable 0\n')
        result = watcher.poll(0)
        self.assertEqual(result.to_dict()['changes']['memory.under_oom']['value'], 1)

    def test_default_rejects_v1_and_opt_in_validates(self):
        with self.assertRaises(NotImplementedError):
            events.watch(self.vm, timeout=0)
        with self.assertRaises(ValueError):
            events.watch_v1(self.vm, timeout=0)

    def test_removal_replacement_and_one_shot_close(self):
        watcher = events.watch_v1(self.vm, timeout=0.01)
        old = self.path + '.old'
        os.rename(self.path, old)
        os.makedirs(self.path)
        event = watcher.poll(0)
        self.assertEqual(event.type, 'removed')
        self.assertIsNone(watcher.poll(0))
        watcher.close()

    def test_freezer_state_lifecycle_and_v2_rejection(self):
        from cgroupspy.v2 import V2Tree
        unified = os.path.join(self.root, 'unified')
        os.mkdir(unified)
        with open(os.path.join(unified, 'cgroup.controllers'), 'w') as stream:
            stream.write('cpu memory\n')
        with V2Tree(unified) as tree:
            with self.assertRaises(ValueError):
                events.watch_v1(tree.root, timeout=0.01)


if __name__ == '__main__':
    unittest.main()
