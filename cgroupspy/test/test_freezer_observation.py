import os
import shutil
import tempfile
import unittest

from cgroupspy import events
from cgroupspy.vm import VMTree


class FreezerObservationTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='cgroupspy-freezer-watch-')
        self.addCleanup(shutil.rmtree, self.root)
        self.rel = os.path.join('machine.slice', 'guest.libvirt-qemu')
        for controller in ('memory', 'freezer'):
            os.makedirs(os.path.join(self.root, controller, self.rel))
        self.inventory = VMTree.discover(
            self.root, version=1,
            controller_map={'memory': ('memory',), 'freezer': ('freezer',)})
        self.addCleanup(self.inventory.close)
        self.vm = self.inventory.get_vm_node('guest')
        self.put('memory', 'memory.failcnt', '1\n')
        self.put('memory', 'memory.oom_control', 'under_oom 0\noom_kill_disable 0\n')

    def put(self, controller, name, value):
        with open(os.path.join(self.root, controller, self.rel, name), 'w') as stream:
            stream.write(value)

    def remove(self, controller, name):
        os.unlink(os.path.join(self.root, controller, self.rel, name))

    def test_freezer_only_group_and_read_only_state(self):
        self.put('freezer', 'freezer.state', 'FREEZING\n')
        watcher = events.watch_v1(self.vm, timeout=0.01)
        self.addCleanup(watcher.close)
        self.assertEqual(self.vm.node.controllers[b'freezer'].state, 'FREEZING')
        with self.assertRaises(RuntimeError):
            self.vm.node.controllers[b'freezer'].state = 'FROZEN'
        self.put('freezer', 'freezer.state', 'FROZEN\n')
        event = watcher.poll(0)
        self.assertEqual(event.to_dict()['changes']['freezer.state']['value'], 'frozen')

    def test_mixed_freezer_memory_queue_and_missing_state(self):
        self.put('freezer', 'freezer.state', 'THAWED\n')
        watcher = events.watch_v1(self.vm, timeout=0.01)
        self.addCleanup(watcher.close)
        self.put('freezer', 'freezer.state', 'FROZEN\n')
        self.put('memory', 'memory.failcnt', '2\n')
        first = watcher.poll(0)
        second = watcher.poll(0)
        self.assertEqual(first.type, 'lifecycle')
        self.assertEqual(first.to_dict()['changes']['freezer.state']['value'], 'frozen')
        self.assertEqual(second.type, 'memory')
        self.assertEqual(second.to_dict()['changes']['memory.failcnt']['value'], 2)
        self.remove('freezer', 'freezer.state')
        missing = watcher.poll(0)
        self.assertEqual(missing.to_dict()['changes']['freezer.state']['availability'], 'unavailable')
        self.assertIsNone(missing.to_dict()['changes']['freezer.state']['value'])


if __name__ == '__main__':
    unittest.main()
