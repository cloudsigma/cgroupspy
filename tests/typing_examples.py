"""Static examples for cgroupspy's public PEP 561 API; never run as tests."""
from typing import Optional
from cgroupspy.contenttypes import DeviceAccess, DeviceThrottle
from cgroupspy.diagnostics import DiagnosticReport
from cgroupspy.discovery import Hierarchy, discover
from cgroupspy.events import Event, Watcher
from cgroupspy.metrics import Snapshot
from cgroupspy.nodes import Node, NodeControlGroup, NodeVM
from cgroupspy.topology import Topology
from cgroupspy.units import format_bytes, parse_bytes, parse_cpu, parse_rate
from cgroupspy.v2 import V2Node
from cgroupspy.vm import VM, VMTree
from cgroupspy.trees import VMTree as LegacyVMTree


def public_api_examples(node: NodeVM, v2: V2Node, legacy: LegacyVMTree) -> None:
    h: list[Hierarchy] = discover(b"", b"")
    hierarchy = Hierarchy(2, b"/sys/fs/cgroup")
    current: Optional[bytes] = hierarchy.current_path
    legacy_match: Optional[NodeVM] = legacy.get_vm_node("guest", strict=True)
    legacy_matches: list[NodeVM] = legacy.get_vm_nodes("guest")
    unit_values: tuple[int, float, float, str] = (
        parse_bytes("1 KiB"), parse_rate("1 MiB/s"), parse_cpu("2 cores"), format_bytes(2048))
    access = DeviceAccess("c", 1, 2, "rw")
    throttle = DeviceThrottle(1000, 8, 0)
    vm = VM(node, 1, "guest")
    snap: Snapshot = vm.snapshot(fields=["cpu", "memory"])
    data = snap.to_dict()
    delta = snap.delta(snap)
    report: DiagnosticReport = vm.diagnose()
    report_dict = report.to_dict()
    watcher: Watcher = vm.watch(timeout=0.1)
    event: Optional[Event] = watcher.poll(timeout=0)
    topology = Topology.discover()
    findings = topology.check(vm)
    v2.memory.peak
    v2.memory.numa_stat
    v2.cpu.max_burst
    v2.io.reset_weight("8:0")
    page = v2.hugetlb["2MB"]
    page.current
    _node_name: bytes = node.name
    _ = (h, current, legacy_match, legacy_matches, unit_values, access, throttle,
         data, delta, report_dict, event, findings, _node_name)
