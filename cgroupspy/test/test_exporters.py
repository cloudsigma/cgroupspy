import json
import os
import subprocess
import sys
import tempfile
import shutil
from unittest import TestCase
try:
    from unittest import mock
except ImportError:
    import mock

from cgroupspy.exporters import PrometheusCollector, OpenTelemetryExporter, instance_label


class ExportersTest(TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='exporters-')
        self.vm = mock.Mock()
        self.vm.version = 2
        self.vm.name = 'private guest'
        self.vm.uuid = None
        self.vm.raw_path = '/secret/private guest'
        self.vm.vcpus_by_id = {}
        self.vm.node = type('Node', (object,), {})()
        self.vm.node.full_path = self.root
        self.vm.node.read_raw = self._read
        self.vm.is_stale.return_value = False
        self.calls = 0
        self.addCleanup(shutil.rmtree, self.root)
        self.put('cpu.stat', 'usage_usec 2000000\nnr_periods 10\nnr_throttled 1\nthrottled_usec 1000\n')
        self.put('cpu.max', 'max 100000')
        self.put('memory.current', '42')
        self.put('memory.max', '100')
        self.put('memory.events', 'oom_kill 2\n')
        self.put('io.stat', '8:0 rbytes=10 wbytes=20 rios=1 wios=2\n')
        self.put('cpu.pressure', 'some avg10=1.0 avg60=0 avg300=0 total=10\n')
        self.put('memory.pressure', 'some avg10=0 avg60=0 avg300=0 total=20\n')
        self.put('io.pressure', 'some avg10=0 avg60=0 avg300=0 total=30\n')

    def put(self, name, value):
        path = os.path.join(self.root, name)
        with open(path, 'w') as stream:
            stream.write(value)

    def _read(self, filename):
        with open(os.path.join(self.root, filename), 'r') as stream:
            return stream.read()

    def test_prometheus_collects_real_families_and_hashed_label(self):
        try:
            from prometheus_client import CollectorRegistry, generate_latest
        except ImportError:
            self.skipTest('prometheus_client extra is not installed')
        registry = CollectorRegistry()
        registry.register(PrometheusCollector(lambda: [self.vm]))
        output = generate_latest(registry).decode('utf-8')
        self.assertIn('cgroupspy_cpu_usage_seconds_total', output)
        self.assertIn('cgroupspy_memory_current_bytes', output)
        self.assertIn('cgroupspy_io_read_bytes_total', output)
        self.assertIn('cgroupspy_pressure_stall_seconds_total', output)
        self.assertNotIn('private guest', output)
        self.assertIn(instance_label(self.vm.raw_path), output)

    def test_duplicate_instance_is_emitted_once(self):
        try:
            from prometheus_client import CollectorRegistry, generate_latest
        except ImportError:
            self.skipTest('prometheus_client extra is not installed')
        registry = CollectorRegistry()
        registry.register(PrometheusCollector(lambda: [self.vm, self.vm]))
        output = generate_latest(registry).decode('utf-8')
        metric = 'cgroupspy_memory_current_bytes{instance="%s"} 42.0' % instance_label(self.vm.raw_path)
        self.assertEqual(output.count(metric), 1)

    def test_source_refreshes_every_scrape_and_errors_are_safe(self):
        try:
            from prometheus_client import CollectorRegistry
        except ImportError:
            self.skipTest('prometheus_client extra is not installed')
        source = mock.Mock(side_effect=[[self.vm], []])
        registry = CollectorRegistry()
        registry.register(PrometheusCollector(source))
        list(registry.collect())
        list(registry.collect())
        self.assertEqual(source.call_count, 2)

    def test_cli_help_is_dependency_lazy(self):
        from cgroupspy import exporters
        with mock.patch.object(exporters, '_discover_source'):
            with self.assertRaises(SystemExit):
                exporters.main(['--help'])

    def test_standalone_once_discovers_and_exits(self):
        root = tempfile.mkdtemp(prefix='standalone-', dir=self.root)
        self.addCleanup(shutil.rmtree, root)
        with open(os.path.join(root, 'cgroup.controllers'), 'w') as stream:
            stream.write('cpu memory io')
        scope = os.path.join(root, r'machine-qemu\x2d1\x2dsecret.scope')
        os.mkdir(scope)
        for name, value in (
                ('cpu.stat', 'usage_usec 2000000\nnr_periods 10\nnr_throttled 1\nthrottled_usec 1000\n'),
                ('memory.current', '42\n'), ('memory.max', '100\n'),
                ('memory.events', 'oom_kill 2\n'),
                ('io.stat', '8:0 rbytes=10 wbytes=20 rios=1 wios=2\n'),
                ('cpu.pressure', 'some avg10=1 avg60=0 avg300=0 total=10\n'),
                ('memory.pressure', 'some avg10=0 avg60=0 avg300=0 total=20\n'),
                ('io.pressure', 'some avg10=0 avg60=0 avg300=0 total=30\n')):
            with open(os.path.join(scope, name), 'w') as stream:
                stream.write(value)
        env = os.environ.copy()
        env['PYTHONPATH'] = os.getcwd() + os.pathsep + env.get('PYTHONPATH', '')
        proc = subprocess.Popen(
            [sys.executable, '-B', '-m', 'cgroupspy.exporters', '--root', root, '--once'],
            cwd=os.getcwd(), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stdout, stderr = proc.communicate()
        self.assertEqual(proc.returncode, 0, stderr.decode('utf-8', 'replace'))
        output = stdout.decode('utf-8')
        self.assertIn('cgroupspy_cpu_usage_seconds_total', output)
        self.assertIn('cgroupspy_collection_errors 0.0', output)
        self.assertNotIn('secret', output)

    def test_otel_registers_injected_meter(self):
        class Instrument(object):
            pass
        class Meter(object):
            def __init__(self):
                self.calls = []
            def create_observable_gauge(self, name, callbacks, description=None):
                self.calls.append((name, callbacks, description))
                return Instrument()
            def create_observable_counter(self, name, callbacks, description=None):
                self.calls.append((name, callbacks, description))
                return Instrument()
        meter = Meter()
        exporter = OpenTelemetryExporter(meter, lambda: [self.vm]).register()
        self.assertIsInstance(exporter, OpenTelemetryExporter)
        # One instrument per exported metric: pressure is a single
        # resource-labelled family, not three duplicate registrations.
        names = [call[0] for call in meter.calls]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(meter.calls), 12)
        values = meter.calls[0][1][0]()
        self.assertTrue(values)
        pressure = [call for call in meter.calls
                    if call[0] == 'cgroupspy_pressure_stall_seconds_total'][0]
        observations = pressure[1][0]()
        resources = set()
        for observation in observations:
            attributes = getattr(observation, 'attributes', None)
            if attributes is None:
                attributes = observation[1]
            resources.add(attributes['resource'])
        self.assertEqual(resources, set(('cpu', 'memory', 'io')))

    def test_port_validation_and_loopback(self):
        from cgroupspy.exporters import _validate_port, _validate_loopback
        self.assertEqual(_validate_port('9469'), 9469)
        self.assertRaises(ValueError, _validate_port, 0)
        self.assertRaises(ValueError, _validate_port, 65536)
        self.assertRaises(ValueError, _validate_loopback, '0.0.0.0')

    def native_inventory(self):
        from cgroupspy.vm import VMTree
        self.put('cgroup.controllers', 'cpu memory io')
        os.mkdir(os.path.join(self.root, 'test.libvirt-qemu'))
        for filename in ('cpu.stat', 'memory.current', 'cpu.pressure', 'io.pressure', 'memory.pressure'):
            shutil.copyfile(os.path.join(self.root, filename),
                            os.path.join(self.root, 'test.libvirt-qemu', filename))
        return VMTree.discover(self.root)

    def test_repeated_collection_does_not_close_borrowed_tree(self):
        try:
            from prometheus_client import CollectorRegistry, generate_latest
        except ImportError:
            self.skipTest('Prometheus extra not installed')
        with self.native_inventory() as inventory:
            original = inventory.vms[0]
            registry = CollectorRegistry()
            registry.register(PrometheusCollector(inventory))
            for unused in range(2):
                text = generate_latest(registry).decode('utf-8')
                self.assertIn('cgroupspy_collection_errors 0.0', text)
                self.assertIn('cgroupspy_memory_current_bytes{', text)
                self.assertIs(original, inventory.vms[0])
                self.assertFalse(original.is_stale())

    def test_sdk_pressure_includes_all_three_resources(self):
        try:
            from opentelemetry.sdk.metrics import MeterProvider
            from opentelemetry.sdk.metrics.export import InMemoryMetricReader
        except ImportError:
            self.skipTest('OpenTelemetry SDK not installed')
        reader = InMemoryMetricReader()
        provider = MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
        self.addCleanup(provider.shutdown)
        with self.native_inventory() as inventory:
            OpenTelemetryExporter(provider.get_meter('cgroupspy.test'), inventory).register()
            resources = set()
            for resource in reader.get_metrics_data().resource_metrics:
                for scope in resource.scope_metrics:
                    for metric in scope.metrics:
                        if metric.name == 'cgroupspy_pressure_stall_seconds_total':
                            resources.update(point.attributes['resource'] for point in metric.data.data_points)
            self.assertEqual(resources, set(['cpu', 'memory', 'io']))
