import os
import shutil
import tempfile
import unittest

from cgroupspy.vm import VMTree
from cgroupspy.trees import VMTree as LegacyVMTree


class VMInventoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='cgroupspy-vm-')

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def mkdir(self, *parts):
        path = os.path.join(self.tmp, *parts)
        if not os.path.isdir(path):
            os.makedirs(path)
        return path

    def test_v1_escaped_name_and_thread_indexes(self):
        root = self.mkdir('cpu')
        guest = self.mkdir('cpu', 'machine.slice', 'guest\\x2dname.libvirt-qemu')
        for name in ('vcpu0', 'vcpu3', 'iothread12', 'emulator'):
            os.mkdir(os.path.join(guest, name))
        with VMTree.discover(root, version=1) as inventory:
            vm = inventory.get_vm_node('guest\\x2dname')
            self.assertEqual(vm.version, 1)
            self.assertEqual(vm.name, 'guest\\x2dname')
            self.assertEqual(sorted(vm.vcpus_by_id), [0, 3])
            self.assertEqual(sorted(vm.iothreads_by_id), [12])
            self.assertEqual(vm.emulator.name, b'emulator')
            self.assertEqual(vm.raw_path, '/machine.slice/guest\\x2dname.libvirt-qemu')

    def test_duplicate_strict_plural_and_stale_replacement(self):
        root = self.mkdir('cpu')
        for i in (1, 2):
            self.mkdir('cpu', str(i), 'same.libvirt-qemu')
        with VMTree.discover(root, version=1) as inventory:
            self.assertEqual(len(inventory.get_vm_nodes('same')), 2)
            with self.assertRaises(ValueError):
                inventory.get_vm_node('same')
            vm = inventory.vms[0]
            target = vm.node.nodes[0].full_path.decode()
            os.rename(target, target + '.old')
            os.mkdir(target)
            self.assertTrue(vm.is_stale())
            inventory.refresh()
            self.assertEqual(len(inventory.get_vm_nodes('same')), 2)

    def test_v2_identity_and_indexed_access(self):
        root = self.mkdir('unified')
        with open(os.path.join(root, 'cgroup.controllers'), 'w') as stream:
            stream.write('cpu memory\n')
        guest = self.mkdir('unified', 'domain-abc.scope')
        for name in ('vcpu2', 'iothread0', 'emulator'):
            os.mkdir(os.path.join(guest, name))
        with VMTree.discover(root, version=2) as inventory:
            vm = inventory.get_vm_node('domain-abc.scope')
            self.assertEqual(vm.version, 2)
            self.assertEqual(vm.vcpus_by_id[2].name, 'vcpu2')
            self.assertEqual(vm.iothreads_by_id[0].name, 'iothread0')
            self.assertEqual(vm.uuid, None)
            self.assertEqual(vm.emulator.name, 'emulator')

    def test_legacy_tree_keeps_dict_and_adds_plural(self):
        root = self.mkdir('cpu')
        for parent in ('a', 'b'):
            guest = self.mkdir('cpu', parent, 'same.libvirt-qemu')
            os.mkdir(os.path.join(guest, 'emulator'))
        tree = LegacyVMTree(root_path=root, read_only=True, create_missing=False)
        self.assertIsInstance(tree.vms, dict)
        self.assertEqual(len(tree.get_vm_nodes('same')), 2)
        self.assertIsNotNone(tree.get_vm_node('same'))
        with self.assertRaises(ValueError):
            tree.get_vm_node('same', strict=True)


if __name__ == '__main__':
    unittest.main()
