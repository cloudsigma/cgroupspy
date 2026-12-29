"""Non-root v1 inventory and throttling below a VM's parent cgroup."""
import errno
import os
import shutil
import tempfile
import unittest

import mock

from cgroupspy.diagnostics import DiagnosticReport, _window_starvation
from cgroupspy.vm import VMTree


class ScopedInventoryTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.scope = 'machine.slice/machine-qemu-42-demo.scope'
        for ctrl in ('cpu,cpuacct', 'memory'):
            os.makedirs(os.path.join(self.root, ctrl, self.scope, 'libvirt', 'vcpu0'))
        self.other = os.path.join(self.root, 'memory', 'private.slice')
        os.mkdir(self.other)

    def deny(self, path):
        original = os.listdir

        def guarded(name):
            if name == path.encode('ascii') or name == path:
                raise OSError(errno.EACCES, 'denied')
            return original(name)
        return mock.patch('os.listdir', side_effect=guarded)

    def test_selected_scope_does_not_visit_unrelated_slice(self):
        with self.deny(self.other):
            self.assertRaises(OSError, VMTree.discover, self.root, version=1)
            with VMTree(self.root, version=1, v1_subtree=self.scope) as tree:
                vm, = tree.vms
                self.assertEqual(vm.name, 'demo')
                self.assertEqual(set(vm.node.controllers), set([b'cpu', b'cpuacct', b'memory']))
                self.assertEqual(list(vm.vcpus_by_id), [0])
                tree.refresh()
                self.assertTrue(vm.is_stale())

    def test_denial_inside_scope_fails_refresh_without_losing_inventory(self):
        with VMTree(self.root, version=1, v1_subtree=self.scope) as tree:
            vm, = tree.vms
            with self.deny(os.path.join(self.root, 'memory', self.scope)):
                with self.assertRaises(OSError) as exc:
                    tree.refresh()
                self.assertEqual(exc.exception.errno, errno.EACCES)
                self.assertIs(tree.vms[0], vm)
                self.assertFalse(vm.is_stale())

    def test_scope_lookup_denial_is_not_treated_as_missing(self):
        target = os.path.join(self.root, 'memory', self.scope).encode('ascii')
        original = os.lstat

        def guarded(name, *args, **kwargs):
            if name == target:
                raise OSError(errno.EACCES, 'denied')
            return original(name, *args, **kwargs)

        with mock.patch('os.lstat', side_effect=guarded):
            with self.assertRaises(OSError) as exc:
                VMTree.discover(self.root, version=1, v1_subtree=self.scope)
            self.assertEqual(exc.exception.errno, errno.EACCES)

    def test_missing_scope_is_not_created_and_does_not_widen_scan(self):
        with VMTree(self.root, version=1, v1_subtree='absent') as tree:
            self.assertFalse(tree.vms)
        self.assertFalse(os.path.exists(os.path.join(self.root, 'memory', 'absent')))

    def test_invalid_or_inapplicable_scope_fails_closed(self):
        for path in ('', '/', ' ', '..', 'a/../b', '/absolute', 'a//b', './b'):
            self.assertRaises(ValueError, VMTree.discover, self.root, version=1, v1_subtree=path)
        self.assertRaises(ValueError, VMTree.discover, self.root, version=2, v1_subtree=self.scope)


class ChildThrottleTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)

    def put(self, path, value):
        with open(os.path.join(self.root, path), 'w') as stream:
            stream.write(value)

    def exercise(self, version):
        parent = 'machine-qemu-42-demo.scope'
        if version == 1:
            parent = 'cpu,cpuacct/' + parent
        else:
            self.put('cgroup.controllers', 'cpu')
        child = parent + '/libvirt/vcpu2'
        os.makedirs(os.path.join(self.root, child))

        def update(periods, limited):
            for path in (parent, child):
                stat = 'nr_periods %d\nnr_throttled %d\n' % (periods, limited if path == child else 0)
                if version == 1:
                    self.put(path + '/cpuacct.usage', '20000')
                    self.put(path + '/cpu.cfs_quota_us', '25000' if path == child else '-1')
                    self.put(path + '/cpu.cfs_period_us', '100000')
                else:
                    stat += 'usage_usec 20\n'
                    self.put(path + '/cpu.max', '25000 100000' if path == child else 'max 100000')
                self.put(path + '/cpu.stat', stat)

        update(100, 5)
        with VMTree(self.root, version=version) as tree:
            vm, = tree.vms
            before = vm.snapshot()
            update(200, 55)
            after = vm.snapshot()
            delta = after.delta(before)
            self.assertEqual(delta['throttled_periods_pct'], 0)
            self.assertEqual(delta['vcpu_throttled_periods_pct'], {'2': 50.0})
            self.assertEqual(after.to_dict()['vcpus']['2']['entitlement_cores'], .25)
            report = DiagnosticReport(vm, before, after, delta)
            self.assertIn('vcpu_throttling', [f['code'] for f in report.findings])
            update(300, 1)
            self.assertIsNone(vm.snapshot().delta(after)['vcpu_throttled_periods_pct']['2'])
            os.rename(os.path.join(self.root, child), os.path.join(self.root, child + '-old'))
            os.mkdir(os.path.join(self.root, child))
            update(400, 90)
            self.assertIsNone(vm.snapshot().delta(after)['vcpu_throttled_periods_pct']['2'])

    def test_v1(self):
        self.exercise(1)

    def test_v2(self):
        self.exercise(2)

    def test_child_throttling_excludes_starvation_without_throttling(self):
        delta = dict(generation_stable=True, capacity_stable=True, interval_seconds=1,
                     cpu_cores=.2, cpu_entitlement_cores=1,
                     pressure_stall_deltas_usec={'cpu': {'full': 200000}},
                     counter_deltas={'cpu_periods': 10, 'throttled_periods': 0})
        self.assertTrue(_window_starvation(delta))
        delta['vcpu_throttled_periods_pct'] = {'2': 50.0}
        self.assertIsNone(_window_starvation(delta))
