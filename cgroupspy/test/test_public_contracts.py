"""Regression coverage for high-level public API contracts."""
import unittest

from cgroupspy.diagnostics import analyse_contention
from cgroupspy.exporters import OpenTelemetryExporter
from cgroupspy.vm import VMTree


class PublicContractTests(unittest.TestCase):
    def test_contention_result_is_dictionary(self):
        result = analyse_contention([], interval=0.001)
        self.assertIsInstance(result, dict)
        self.assertIn('reports', result)

    def test_otel_register_returns_exporter(self):
        class Meter(object):
            def create_observable_gauge(self, *args, **kwargs):
                return object()
            def create_observable_counter(self, *args, **kwargs):
                return object()
        exporter = OpenTelemetryExporter(Meter(), lambda: [])
        self.assertIs(exporter.register(), exporter)

    def test_vm_inventory_vms_is_read_only(self):
        inventory = VMTree(root_path='/not-used')
        with self.assertRaises(AttributeError):
            inventory.vms = ()


if __name__ == '__main__':
    unittest.main()
