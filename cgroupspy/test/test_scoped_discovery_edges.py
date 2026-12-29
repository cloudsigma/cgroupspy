"""Edge cases for fail-closed, scoped v1 VM discovery."""
import errno
import os
import shutil
import tempfile
import unittest

import mock

from cgroupspy.vm import VMTree


class ScopedDiscoveryEdgeTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.scope = r'machine.slice/machine-qemu\x2d42\x2dtest.scope'

    def make_controller(self, controller, suffix=''):
        path = os.path.join(self.root, controller, self.scope + suffix)
        os.makedirs(path)
        return path

    def test_missing_and_below_vm_selectors_do_not_return_ancestor(self):
        guest = self.make_controller('cpu,cpuacct')
        os.makedirs(os.path.join(guest, 'libvirt', 'vcpu0'))
        for selected in (self.scope + '/libvirt/missing', self.scope + '/missing'):
            with VMTree(self.root, version=1, v1_subtree=selected) as tree:
                self.assertEqual(tree.vms, ())

    def test_partial_controller_match_and_escaped_scope_are_exact(self):
        self.make_controller('cpu,cpuacct')
        self.make_controller('memory', suffix='-extra')
        with VMTree(self.root, version=1, v1_subtree=self.scope) as tree:
            self.assertEqual([vm.raw_path for vm in tree.vms],
                             ['/' + self.scope])
            self.assertEqual(tree.vms[0].name, 'test')

    def test_partition_root_and_controller_alias_remain_supported(self):
        partition = os.path.join(self.root, 'cpu,cpuacct', 'machine.slice')
        guest = os.path.join(partition, r'machine-qemu\x2d42\x2dtest.scope')
        os.makedirs(guest)
        os.symlink('cpu,cpuacct', os.path.join(self.root, 'cpu'))
        with VMTree(self.root, version=1, v1_subtree='machine.slice') as tree:
            self.assertEqual(len(tree.vms), 1)
        with VMTree(self.root, version=1, v1_subtree=self.scope) as tree:
            self.assertEqual(len(tree.vms), 1)

    def test_removed_and_reappearing_scope_does_not_expand_on_refresh(self):
        guest = self.make_controller('cpu,cpuacct')
        os.makedirs(os.path.join(guest, 'libvirt', 'vcpu0'))
        extra = os.path.join(self.root, 'cpu,cpuacct', 'machine.slice',
                             'machine-qemu\\x2d99\\x2dother.scope')
        os.makedirs(extra)
        with VMTree(self.root, version=1, v1_subtree=self.scope) as tree:
            self.assertEqual(len(tree.vms), 1)
            shutil.rmtree(guest)
            self.assertEqual(tree.refresh().vms, ())
            os.makedirs(guest)
            self.assertEqual(len(tree.refresh().vms), 1)

    def test_scoped_stat_denial_propagates_and_refresh_preserves_inventory(self):
        guest = self.make_controller('cpu,cpuacct')
        child = os.path.join(guest, 'libvirt', 'vcpu0')
        os.makedirs(child)
        with VMTree(self.root, version=1, v1_subtree=self.scope) as tree:
            vm, = tree.vms
            child_path = child.encode('ascii')
            original = os.lstat

            def denied(path, *args, **kwargs):
                if path == child_path:
                    raise OSError(errno.EPERM, 'denied')
                return original(path, *args, **kwargs)

            with mock.patch('os.lstat', side_effect=denied):
                with self.assertRaises(OSError) as exc:
                    tree.refresh()
            self.assertEqual(exc.exception.errno, errno.EPERM)
            self.assertIs(tree.vms[0], vm)
            self.assertFalse(vm.is_stale())
            refreshed = tree.refresh().vms[0]
            self.assertIsNot(refreshed, vm)

    def test_scoped_child_recheck_denial_propagates(self):
        guest = self.make_controller('cpu,cpuacct')
        child = os.path.join(guest, 'libvirt', 'vcpu0')
        os.makedirs(child)
        with VMTree(self.root, version=1, v1_subtree=self.scope) as tree:
            target = child.encode('ascii')
            original = os.lstat
            original_listdir = os.listdir
            listed_child = [False]

            def listing(path):
                result = original_listdir(path)
                if path == target:
                    listed_child[0] = True
                return result

            def denied(path, *args, **kwargs):
                if path == target and listed_child[0]:
                    raise OSError(errno.EACCES, 'denied')
                return original(path, *args, **kwargs)

            with mock.patch('os.lstat', side_effect=denied), \
                    mock.patch('os.listdir', side_effect=listing):
                with self.assertRaises(OSError) as exc:
                    tree.refresh()
            self.assertEqual(exc.exception.errno, errno.EACCES)

if __name__ == '__main__':
    unittest.main()
