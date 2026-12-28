"""Public effects and partial application across the explicit membership helpers."""
import errno
import os
import shutil
import tempfile
from unittest import TestCase

import mock

from cgroupspy.controllers import CpuController
from cgroupspy.interfaces import BatchWriteError
from cgroupspy.nodes import Node
from cgroupspy.topology import Topology
from cgroupspy.units import parse_cpu, parse_rate


class NativeControls(TestCase):
    def test_membership_targets_and_failure_progress(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        controller = CpuController(Node(directory))
        controller.attach_process(323)
        controller.attach_thread(49)
        for filename, expected in [('cgroup.procs', '323'), ('tasks', '49')]:
            with open(os.path.join(directory, filename)) as stream:
                self.assertEqual(stream.read(), expected)
        error = IOError(errno.ESRCH, 'gone')
        with mock.patch.object(controller, 'set_property', side_effect=[None, error]) as write:
            with self.assertRaises(BatchWriteError) as caught:
                controller.attach_processes([10, 20, 30])
        self.assertEqual(write.call_count, 2)
        self.assertEqual(caught.exception.completed, ('10',))
        self.assertEqual(caught.exception.completed_records, ('10',))
        self.assertEqual(caught.exception.record_index, 1)
        self.assertEqual(caught.exception.failed_record, '20')
        self.assertEqual(caught.exception.errno, errno.ESRCH)

    def test_policy_numeric_values(self):
        self.assertEqual(parse_cpu(4), 4)
        self.assertEqual(parse_cpu(0.75), 0.75)
        self.assertEqual(parse_rate(128), 128)

    def test_parent_mask_and_child_are_not_competing_guests(self):
        topo = Topology('/not/present')
        mask = type('Mask', (), {'cpus': set([1])})()
        vcpu = type('Node', (), {'cpuset': mask})()
        vm = {'name': 'one', 'requested_cpus': '1', 'vcpus_by_id': {0: vcpu}}
        self.assertEqual(topo.check_all([vm]), [])
        vm['vcpus_by_id'][1] = vcpu
        self.assertEqual([f['code'] for f in topo.check_all([vm])], ['overlapping_vcpu_pins'])
