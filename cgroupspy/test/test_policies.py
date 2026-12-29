import os
import shutil
import tempfile
import unittest

from cgroupspy.v2 import V2Tree
from cgroupspy import policies
from cgroupspy.policies import ResourcePolicy, PolicyError, ApplyError


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='cgroupspy-policy-')
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = os.path.join(self.tmp, 'delegated')
        os.mkdir(self.root)
        self._file('cgroup.controllers', 'cpu memory io pids cpuset\n')
        self._file('cpu.max', 'max 100000\n')
        self._file('cpu.weight', '100\n')
        self._file('cpuset.cpus', '0-3\n')
        self._file('memory.high', 'max\n')
        self._file('memory.max', 'max\n')
        self._file('pids.max', 'max\n')
        self._file('io.max', '8:0 rbps=max wbps=max riops=max wiops=max\n')
        self.tree = V2Tree(self.root, writable=True, delegated=True)
        self.addCleanup(self.tree.close)
        self.node = self.tree.root

    def _file(self, name, data):
        with open(os.path.join(self.root, name), 'w') as f: f.write(data)

    def test_sparse_plan_dry_run_and_noop(self):
        plan = ResourcePolicy(memory_max='16GiB', cpu_cores=2).plan(self.node)
        self.assertEqual(len(plan.diff()), 2)
        self.assertEqual(plan.apply.__name__, 'apply')
        self.assertEqual(ResourcePolicy().plan(self.node).apply().status, 'no-op')

    def test_validation(self):
        for kwargs in ({'memory_max':'16GBoops'}, {'cpu_cores':0}, {'cpu_weight':10001},
                       {'read_iops':2}, {'device':'8/x'}, {'cpus':'2-2'}):
            self.assertRaises((ValueError, TypeError), ResourcePolicy, **kwargs)

    def test_apply_explicit_and_readback(self):
        plan = ResourcePolicy(cpu_cores=2, memory_high='14GiB', memory_max='16GiB',
                              device='8:0', read_iops=5000, write_iops=2000,
                              read_bps='1MiB/s', write_bps='2MiB/s').plan(self.node)
        self.assertRaises(PolicyError, plan.apply)
        result = plan.apply(ownership_confirmed=True)
        self.assertEqual(result.status, 'applied')
        self.assertIn('io_limits', result.completed)
        self.assertEqual(self.node.read_raw('cpu.max').strip(), '200000 100000')
        self.assertIn('riops=5000', self.node.read_raw('io.max'))
        self.assertIn('rbps=1048576', self.node.read_raw('io.max'))
        self.assertEqual(ResourcePolicy(cpu_cores=2, memory_high='14GiB', memory_max='16GiB',
                              device='8:0', read_iops=5000, write_iops=2000,
                              read_bps='1MiB/s', write_bps='2MiB/s').plan(self.node).diff(), [])
        self._file('io.max', '8:0 rbps=77 wbps=88 riops=99 wiops=111\\n')
        ResourcePolicy(device='8:0', read_iops=5000).plan(self.node).apply(True)
        self.assertIn('wbps=88', self.node.read_raw('io.max'))
        self.assertIn('riops=5000', self.node.read_raw('io.max'))

    def test_readonly_inventory_and_drift(self):
        class VM(object): pass
        vm = VM(); vm.node = self.node; vm.version = 2; vm.is_stale = False
        plan = ResourcePolicy(cpu_cores=1).plan(vm)
        self.assertTrue(plan.readonly)
        self.assertRaises(PolicyError, plan.apply, True)
        plan = ResourcePolicy(cpu_cores=1).plan(self.node)
        self._file('cpu.max', '50000 100000\n')
        self.assertRaises(PolicyError, plan.apply, True)

    def test_memory_high_before_max(self):
        plan = ResourcePolicy(memory_high='14GiB', memory_max='16GiB').plan(self.node)
        self.assertEqual([x['field'] for x in plan.diff()], ['memory_high','memory_max'])

    def test_stale_method_called_and_truthy_method_not_blocked(self):
        class VM(object):
            version = 2
            node = None
            calls = 0
            def is_stale(self):
                self.calls += 1
                return False
        vm = VM(); vm.node = self.node
        plan = ResourcePolicy(cpu_cores=1).plan(vm)
        self.assertTrue(vm.calls)
        self.assertTrue(plan.readonly)

    def test_validation_bounds_and_unlimited(self):
        self.assertEqual(ResourcePolicy(read_bps='max', device='8:0').values['read_bps'], 'max')
        self.assertRaises(ValueError, ResourcePolicy, cpu_cores=0.0000001)
        self.assertRaises(ValueError, ResourcePolicy, cpus='0-999999999')
        self.assertRaises(ValueError, ResourcePolicy, cpus='02')
        self.assertRaises(ValueError, ResourcePolicy, memory_max=True)

    def test_cpu_period_preserved_and_subminimum_rejected_preflight(self):
        self._file('cpu.max', 'max 200000\n')
        ResourcePolicy(cpu_cores=2).plan(self.node).apply(True)
        self.assertEqual(self.node.read_raw('cpu.max').strip(), '400000 200000')
        self._file('cpu.max', 'max 100000\n')
        self.assertRaises(ValueError, ResourcePolicy, cpu_cores=0.001)

    def test_scope_paths_are_refused_and_confirmation_is_literal_true(self):
        self.assertRaises(PolicyError, ResourcePolicy(cpu_cores=2).plan(self.node).apply, 1)
        os.mkdir(os.path.join(self.root, 'worker.scope'))
        managed = self.tree.get_node_by_path('worker.scope')
        plan = ResourcePolicy(cpu_cores=2).plan(managed)
        self.assertRaises(PolicyError, plan.apply, True)

    def test_stale_plan_detects_drift_before_any_write(self):
        plan = ResourcePolicy(cpu_cores=2, memory_max='16GiB').plan(self.node)
        self._file('memory.max', '99\n')
        self.assertRaises(PolicyError, plan.apply, True)
        self.assertEqual(self.node.read_raw('cpu.max').strip(), 'max 100000')

    def test_injected_write_failure_reports_completed_fields(self):
        plan = ResourcePolicy(cpu_cores=2, memory_max='16GiB').plan(self.node)
        original = policies._write_fd
        def fail_memory(directory, filename, value):
            if filename == 'memory.max': raise IOError('injected failure')
            return original(directory, filename, value)
        policies._write_fd = fail_memory
        try:
            try: plan.apply(True)
            except ApplyError as error:
                self.assertEqual(error.completed, ('cpu_cores',))
                self.assertEqual(error.failed_field, 'memory_max')
            else: self.fail('expected ApplyError')
        finally: policies._write_fd = original

    def test_readback_mismatch_is_reported(self):
        plan = ResourcePolicy(cpu_cores=2).plan(self.node)
        original = policies._read_fd
        calls = [0]
        def wrong_cpu(directory, filename):
            value = original(directory, filename)
            if filename == 'cpu.max':
                calls[0] += 1
                if calls[0] > 1: return '100000 100000\n'
            return value
        policies._read_fd = wrong_cpu
        try:
            self.assertRaises(ApplyError, plan.apply, True)
        finally: policies._read_fd = original

    def test_finite_memory_max_increase_precedes_high(self):
        self._file('memory.max', '100\n')
        plan = ResourcePolicy(memory_high=200, memory_max=300).plan(self.node)
        self.assertEqual([x['field'] for x in plan.diff()], ['memory_max', 'memory_high'])


if __name__ == '__main__': unittest.main()
