import os
import shutil
import sys
import tempfile
import unittest

import mock

from cgroupspy import discovery
from cgroupspy.vm import VMTree


class InventoryLifecycle(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)

    def modern(self):
        with open(os.path.join(self.root, 'cgroup.controllers'), 'w') as handle:
            handle.write('cpu memory')
        scope = r'machine-qemu\x2d42\x2dweb\x2d01.scope'
        for child in ('vcpu10', 'vcpu1', 'emulator', 'iothread1'):
            os.makedirs(os.path.join(self.root, 'machine.slice', scope, 'libvirt', child))
        return scope

    def test_only_matching_libvirt_domain_is_authoritative(self):
        scope = self.modern()
        libvirt = mock.Mock()
        libvirt.libvirtError = RuntimeError
        conn = libvirt.openReadOnly.return_value
        domain = conn.lookupByID.return_value
        domain.name.return_value = 'web-01'
        domain.ID.return_value = 42
        domain.UUIDString.return_value = 'c802ee44-1d7b-46f1-bbc8-ebc2e5778482'
        with mock.patch.dict(sys.modules, {'libvirt': libvirt}):
            with VMTree.discover(self.root, libvirt_lookup=True) as tree:
                vm = tree.get_vm_node('web-01')
                self.assertIs(vm, tree.get_vm_node(domain.UUIDString.return_value))
                self.assertEqual(vm.raw_path, '/machine.slice/' + scope)
                self.assertEqual(sorted(vm.vcpus_by_id), [1, 10])
                self.assertEqual(vm.iothreads_by_id[1].name, 'iothread1')
                self.assertEqual(vm.emulator.name, 'emulator')
                conn.lookupByID.assert_called_once_with(42)
                domain.ID.return_value = 17
                tree.refresh()
                self.assertIsNone(tree.vms[0].uuid)
                self.assertTrue(vm.is_stale())
                domain.ID.return_value = 42
                domain.name.return_value = 'not-web-01'
                tree.refresh()
                self.assertIsNone(tree.vms[0].uuid)
            self.assertEqual(conn.close.call_count, 3)

    def test_failed_refresh_preserves_previous_and_closes_temporary_tree(self):
        self.modern()
        with VMTree.discover(self.root) as tree:
            old = tree.vms[0]
            tree.resolver = mock.Mock(side_effect=ValueError('failed'))
            before = len(os.listdir('/proc/self/fd'))
            self.assertRaises(ValueError, tree.refresh)
            self.assertEqual(len(os.listdir('/proc/self/fd')), before)
            self.assertIs(old, tree.vms[0])
            self.assertFalse(old.is_stale())
        self.assertTrue(old.is_stale())

    def test_mixed_auto_and_explicit_custom_controller_views(self):
        unified = os.path.join(self.root, 'unified')
        os.mkdir(unified)
        with open(os.path.join(unified, 'cgroup.controllers'), 'w') as handle:
            handle.write('cpu')
        mounts = [discovery.Hierarchy(2, unified)]
        for mount, kind in [('customcpu', 'cpu'), ('custommem', 'memory')]:
            prefix = os.path.join(self.root, mount)
            os.makedirs(os.path.join(prefix, 'qemu', 'guest', 'vcpu2'))
            mounts.append(discovery.Hierarchy(1, prefix, controllers=[kind]))
        with mock.patch('cgroupspy.vm.discovery.discover', return_value=mounts):
            with VMTree.discover() as tree:
                self.assertEqual(tree.version, 2)
                self.assertFalse(tree.vms)
            with VMTree.discover(version=1) as tree:
                self.assertEqual(len(tree.vms), 1)
                vm = tree.get_vm_node('/qemu/guest')
                self.assertEqual(set(vm.node.controllers), set([b'cpu', b'memory']))
                self.assertEqual(set(vm.vcpus_by_id[2].controllers), set(vm.node.controllers))
