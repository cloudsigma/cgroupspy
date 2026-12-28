import os
import shutil
import tempfile
import unittest

from cgroupspy import events, v2


class EventsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='cgroupspy-events-')
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = os.path.join(self.tmp, 'root')
        os.mkdir(self.root)
        self._write('cgroup.controllers', 'cpu memory\n')
        self._write('cgroup.events', 'populated 1\nfrozen 0\n')
        self._write('memory.events', 'high 0\noom 0\noom_kill 0\n')
        self.tree = v2.V2Tree(self.root)
        self.addCleanup(self.tree.close)

    def _write(self, name, data):
        with open(os.path.join(self.root, name), 'w') as stream:
            stream.write(data)

    def test_baseline_change_and_json(self):
        watcher = events.watch(self.tree.root, timeout=0)
        self.addCleanup(watcher.close)
        self._write('memory.events', 'high 2\noom 0\noom_kill 1\n')
        event = watcher.poll(timeout=0)
        self.assertEqual(event.type, 'memory')
        self.assertEqual(event.to_dict()['changes']['memory.events:high']['value'], 2)
        self.assertEqual(event.to_dict()['changes']['memory.events:oom_kill']['value'], 1)
        self.assertEqual(event.to_dict()['type'], 'memory')

    def test_lifecycle_state_and_reset(self):
        watcher = events.watch(self.tree.root, timeout=0)
        self.addCleanup(watcher.close)
        self._write('cgroup.events', 'populated 0\nfrozen 1\n')
        event = watcher.poll(0)
        self.assertEqual(event.type, 'lifecycle')
        self.assertEqual(event.to_dict()['state'], {'populated': 0, 'frozen': 1})
        self._write('memory.events', 'high 0\noom 0\noom_kill 0\n')
        self.assertIsNone(watcher.poll(0))
        self._write('memory.events', 'high 1\noom 0\noom_kill 0\n')
        watcher.poll(0)
        self._write('memory.events', 'high 0\noom 0\noom_kill 0\n')
        event = watcher.poll(0)
        self.assertTrue(event.to_dict()['changes']['memory.events:high']['reset'])

    def test_missing_event_files_and_close(self):
        os.unlink(os.path.join(self.root, 'cgroup.events'))
        os.unlink(os.path.join(self.root, 'memory.events'))
        watcher = events.watch(self.tree.root, timeout=0)
        watcher.close()
        watcher.close()
        self.assertIsNone(watcher.poll(0))

    def test_psi_requires_ownership_and_valid_trigger(self):
        with self.assertRaises(IOError):
            events.watch(self.tree.root, psi={'cpu.pressure': [{'scope': 'some', 'threshold_usec': 10, 'window_usec': 100000}]})
        writable = v2.V2Tree(self.root, writable=True, delegated=True)
        self.addCleanup(writable.close)
        self._write('cpu.pressure', 'some avg10=0.00 avg60=0.00 avg300=0.00 total=0\n')
        watcher = events.watch(writable.root, timeout=0, psi={'cpu.pressure': [{'scope': 'some', 'threshold_usec': 10, 'window_usec': 1000000}]})
        watcher.close()

    def test_setup_failure_closes_previously_opened_fds(self):
        original = events.Watcher._open_file
        opened = []
        def fail_after_one(watcher, name, flags=os.O_RDONLY):
            fd = original(watcher, name, flags)
            opened.append(fd)
            if name == 'memory.events':
                os.close(fd)
                raise IOError('fixture failure')
            return fd
        events.Watcher._open_file = fail_after_one
        try:
            with self.assertRaises(IOError):
                events.watch(self.tree.root, timeout=0)
        finally:
            events.Watcher._open_file = original
        with self.assertRaises(OSError):
            os.fstat(opened[0])

    def test_registration_exception_releases_all_opened_handles(self):
        import mock
        poller = mock.Mock()
        poller.register.side_effect = [None, RuntimeError('registration failed')]
        before = len(os.listdir('/proc/self/fd'))
        with mock.patch('cgroupspy.events.select.poll', return_value=poller):
            with self.assertRaises(RuntimeError):
                events.watch(self.tree.root)
        self.assertEqual(poller.register.call_count, 2)
        self.assertEqual(len(os.listdir('/proc/self/fd')), before)
        self.assertIn('cpu', self.tree.root.available_controllers)

    def test_replacement_detected(self):
        child = os.path.join(self.root, 'guest')
        os.mkdir(child)
        with open(os.path.join(child, 'cgroup.events'), 'w') as stream:
            stream.write('populated 1\nfrozen 0\n')
        with open(os.path.join(child, 'memory.events'), 'w') as stream:
            stream.write('high 0\noom 0\noom_kill 0\n')
        watcher = events.watch(self.tree.get_node_by_path('guest'), timeout=0)
        self.addCleanup(watcher.close)
        os.rename(child, os.path.join(self.root, 'old-guest'))
        os.mkdir(child)
        with open(os.path.join(child, 'cgroup.events'), 'w') as stream:
            stream.write('populated 1\nfrozen 0\n')
        event = watcher.poll(0)
        self.assertEqual(event.type, 'removed')

    def test_simultaneous_memory_and_lifecycle_changes_are_queued(self):
        watcher = events.watch(self.tree.root, timeout=0)
        self.addCleanup(watcher.close)
        self._write('cgroup.events', 'populated 0\nfrozen 1\n')
        self._write('memory.events', 'high 1\noom 0\noom_kill 0\n')
        first = watcher.poll(0)
        second = watcher.poll(0)
        self.assertEqual(first.type, 'lifecycle')
        self.assertEqual(second.type, 'memory')
        self.assertEqual(second.to_dict()['changes']['memory.events:high']['value'], 1)

    def test_psi_readiness_is_pressure_event(self):
        writable = v2.V2Tree(self.root, writable=True, delegated=True)
        self.addCleanup(writable.close)
        self._write('cpu.pressure', 'some avg10=0.00 avg60=0.00 avg300=0.00 total=0\n')
        watcher = events.watch(writable.root, timeout=0, psi={'cpu.pressure': [{'scope': 'some', 'threshold_usec': 10, 'window_usec': 1000000}]})
        self.addCleanup(watcher.close)
        fd = next(iter(watcher._psi_by_fd))
        import select
        class Ready(object):
            def poll(self, timeout):
                return [(fd, select.POLLPRI)]
        watcher._poller = Ready()
        event = watcher.poll(0)
        self.assertEqual(event.type, 'pressure')
        self.assertEqual(event.to_dict()['resource'], 'cpu.pressure')
        self.assertEqual(event.to_dict()['scope'], 'some')
        self.assertEqual(event.to_dict()['threshold_usec'], 10)
        self.assertEqual(event.to_dict()['window_usec'], 1000000)

    def test_psi_rejects_unsupported_window(self):
        writable = v2.V2Tree(self.root, writable=True, delegated=True)
        self.addCleanup(writable.close)
        self._write('cpu.pressure', 'some avg10=0.00 avg60=0.00 avg300=0.00 total=0\n')
        with self.assertRaises(ValueError):
            events.watch(writable.root, psi={'cpu.pressure': [{'scope': 'some', 'threshold_usec': 10, 'window_usec': 100000}]})

    def test_vm_stale_rejected(self):
        class VM(object):
            node = self.tree.root
            def is_stale(self):
                return True
        with self.assertRaises(ValueError):
            events.watch(VM(), timeout=0)


if __name__ == '__main__':
    unittest.main()
