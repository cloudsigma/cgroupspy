import os
import tempfile
import shutil
from unittest import TestCase
try:
    from unittest import mock
except ImportError:
    import mock
from cgroupspy.metrics import snapshot


class Obj(object):
    pass


class MetricsTest(TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='metrics-')
        self.vm = Obj()
        self.vm.version = 2
        self.vm.name = 'guest'
        self.vm.node = Obj()
        self.vm.node.full_path = self.root
        self.vm.node.name = 'guest'

    def tearDown(self):
        shutil.rmtree(self.root)

    def put(self, name, text):
        with open(os.path.join(self.root, name), 'w') as stream:
            stream.write(text)

    def test_v2_rates_and_json(self):
        self.put('cpu.stat', 'usage_usec 1000000\nnr_periods 10\nnr_throttled 2\nthrottled_usec 3000\n')
        self.put('cpu.max', '50000 100000')
        self.put('memory.current', '20')
        self.put('memory.max', 'max')
        self.put('memory.events', 'oom 0\noom_kill 1\n')
        self.put('io.stat', '8:0 rbytes=100 wbytes=200 rios=1 wios=2\n')
        with mock.patch('cgroupspy.metrics._clock', side_effect=[10.0, 12.0]):
            a = snapshot(self.vm)
            self.put('cpu.stat', 'usage_usec 3000000\nnr_periods 12\nnr_throttled 3\nthrottled_usec 4000\n')
            self.put('memory.current', '25')
            self.put('io.stat', '8:0 rbytes=300 wbytes=400 rios=3 wios=4\n')
            b = snapshot(self.vm)
        self.assertEqual(b.to_dict()['cpu']['usage_unit'], 'usec')
        self.assertEqual(b.to_dict()['cpu']['entitlement_cores'], 0.5)
        self.assertEqual(b.delta(a)['rates']['cpu_usage_seconds'], 1.0)
        self.assertEqual(b.delta(a)['io_devices']['8:0']['read_bytes_per_sec'], 100.0)
        self.assertEqual(b.delta(a)['memory_current_delta_bytes'], 5)
        self.assertEqual(b.to_dict()['memory']['max_bytes'], None)

    def test_v1_ns_sparse_and_reset(self):
        self.vm.version = 1
        self.put('cpuacct.usage', '800000000')
        self.put('cpu.cfs_quota_us', '200000')
        self.put('cpu.cfs_period_us', '100000')
        self.put('memory.usage_in_bytes', '0')
        self.put('memory.limit_in_bytes', '4096')
        self.put('blkio.throttle.io_service_bytes', '8:0 Read 100\n8:0 Write 50\n8:0 Sync 800\n8:0 Total 900\n')
        self.put('blkio.throttle.io_serviced', '8:0 Read 3\n8:0 Write 4\n')
        with mock.patch('cgroupspy.metrics._clock', side_effect=[8.0, 7.0]):
            a = snapshot(self.vm)
            self.put('cpuacct.usage', '700000000')
            b = snapshot(self.vm)
        self.assertEqual(a.to_dict()['cpu']['usage_unit'], 'ns')
        self.assertEqual(a.to_dict()['cpu']['usage_native'], 800000000)
        self.assertEqual(a.to_dict()['cpu']['entitlement_cores'], 2.0)
        self.assertEqual(a.to_dict()['io']['devices']['8:0']['rbytes'], 100)
        self.assertEqual(a.to_dict()['io']['devices']['8:0']['wbytes'], 50)
        self.assertEqual(a.to_dict()['io']['devices']['8:0']['rios'], 3)
        self.assertEqual(b.delta(a)['interval_seconds'], None)
        self.assertEqual(b.to_dict()['memory']['current_bytes'], 0)
        self.assertEqual(b.to_dict()['availability']['pressure'], 'unavailable')

    def test_generation_and_device_churn(self):
        self.put('cpu.stat', 'usage_usec 1\n')
        self.put('io.stat', '8:0 rbytes=10 wbytes=0 rios=1 wios=0\n')
        with mock.patch('cgroupspy.metrics._clock', side_effect=[1.0, 2.0]):
            a = snapshot(self.vm)
            self.put('io.stat', '8:1 rbytes=10 wbytes=0 rios=1 wios=0\n')
            b = snapshot(self.vm)
        d = b.delta(a)
        self.assertEqual(d['io_devices']['8:0']['availability'], 'new_or_removed')
        self.assertEqual(d['io_devices']['8:1']['read_iops'], None)

    def test_v2_vcpu_stat_not_cpuacct(self):
        child = Obj()
        child.full_path = self.root
        def read_child(filename):
            if filename == 'cpu.stat':
                return 'usage_usec 2500000\n'
            raise IOError(2, 'missing')
        child.read_raw = read_child
        self.vm.vcpus_by_id = {1: child}
        result = snapshot(self.vm).to_dict()['vcpus']['1']
        self.assertEqual(result['usage'], 2500000)
        self.assertEqual(result['usage_seconds'], 2.5)

    def test_native_v1_controller_folders_are_read_separately(self):
        self.vm.version = 1
        class Controller(object):
            def __init__(self, path): self.full_path = path
        class NativeVM(object):
            pass
        native = NativeVM()
        native.version, native.name = 1, u'guest-\u03bb'
        native.controllers = {'cpuacct': Controller(self.root), 'cpu': Controller(self.root),
                              'memory': Controller(self.root), 'blkio': Controller(self.root)}
        native.full_path = self.root
        native.name = u'guest-\u03bb'
        self.vm.node = native
        self.vm.name = native.name
        self.put('cpuacct.usage', '900000000')
        self.put('cpu.stat', 'nr_periods 4\nnr_throttled 2\n')
        self.put('cpu.cfs_quota_us', '50000')
        self.put('cpu.cfs_period_us', '100000')
        sample = snapshot(self.vm).to_dict()
        self.assertEqual(sample['name'], u'guest-\u03bb')
        self.assertEqual(sample['cpu']['usage_native'], 900000000)
        self.assertEqual(sample['cpu']['throttled_periods'], 2)
        self.assertEqual(sample['cpu']['entitlement_cores'], 0.5)

    def test_legacy_clock_fallback(self):
        with mock.patch('cgroupspy.metrics.time.monotonic', None, create=True), mock.patch('cgroupspy.metrics.time.clock_gettime', None, create=True), mock.patch('cgroupspy.metrics.ctypes.CDLL', side_effect=OSError()):
            from cgroupspy.metrics import _clock
            with mock.patch('cgroupspy.metrics.time.time', return_value=42.0):
                self.assertEqual(_clock(), 42.0)

    def test_real_grouped_v1_controller_views(self):
        from cgroupspy.trees import VMTree
        files = {'cpuacct.usage': '2000000000', 'memory.usage_in_bytes': '17',
                 'cpu.stat': 'nr_periods 100\nnr_throttled 4\nthrottled_time 123000\n',
                 'blkio.throttle.io_service_bytes': '8:0 Write 50\n8:0 Total 50\n'}
        for key, value in files.items():
            path = key.split('.')[0] + '/qemu/guest'
            os.makedirs(os.path.join(self.root, path))
            self.put(path + '/' + key, value)
        self.vm.version = 1
        self.vm.node = VMTree(self.root, read_only=True).get_vm_node('guest')
        sample = snapshot(self.vm).to_dict()
        self.assertEqual(sample['counters']['cpu_usage_seconds'], 2.0)
        self.assertEqual(sample['cpu']['throttled_usec'], 123)
        self.assertEqual(sample['memory']['current_bytes'], 17)
        self.assertEqual(sample['io']['devices']['8:0']['wbytes'], 50)
        self.assertNotIn('wios', sample['io']['devices']['8:0'])
        self.assertEqual(len(sample['generation']['mounts']), 4)

    def test_v2_distinct_thread_roles_and_interval_percentages(self):
        from cgroupspy.v2 import V2Tree
        self.put('cgroup.controllers', 'cpu io')
        for name, usage in (('vcpu1', 50000), ('iothread1', 3)):
            os.mkdir(os.path.join(self.root, name))
            self.put(name + '/cpu.stat', 'usage_usec %s' % usage)
        with V2Tree(self.root) as tree:
            self.vm.node = tree.root
            self.vm.vcpus_by_id = {1: tree.get_node_by_path('/vcpu1')}
            self.vm.iothreads_by_id = {1: tree.get_node_by_path('/iothread1')}
            self.put('cpu.stat', 'usage_usec 0\nnr_periods 10\nnr_throttled 3')
            self.put('io.stat', '8:0 rbytes=2\n8:1 rbytes=4')
            with mock.patch('cgroupspy.metrics._clock', side_effect=[1.0, 3.0]):
                a = snapshot(self.vm)
                self.put('cpu.stat', 'usage_usec 2000000\nnr_periods 20\nnr_throttled 7')
                self.put('io.stat', '8:0 rbytes=8\n8:1 rbytes=6')
                b = snapshot(self.vm)
            self.assertEqual(a.to_dict()['vcpus']['1']['usage'], 50000)
            d = b.delta(a.to_dict())
            self.assertEqual(d['cpu_cores'], 1.0)
            self.assertEqual(d['throttled_periods_pct'], 40.0)
            self.assertEqual(d['io_read_bytes_per_sec'], 4.0)
            self.assertIsNone(d['io_write_iops'])
            self.assertEqual(snapshot(self.vm, fields=[]).to_dict()['counters'], {})
            self.assertRaises(ValueError, snapshot, self.vm, fields=['nonexistent'])

    def test_unsafe_generation_and_nonfinite_pressure_do_not_produce_rates(self):
        self.put('cpu.stat', 'usage_usec 100')
        self.put('cpu.pressure', 'some avg10=nan total=1000')
        with mock.patch('cgroupspy.metrics._identity', return_value={'device': None, 'inode': None}):
            a = snapshot(self.vm)
            self.put('cpu.stat', 'usage_usec 200')
            b = snapshot(self.vm)
        self.assertEqual(a.to_dict()['availability']['cpu_pressure'], 'error')
        self.assertFalse(b.delta(a)['generation_stable'])
        self.assertIsNone(b.delta(a)['cpu_cores'])
