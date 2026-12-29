"""Regression examples for consumer-facing contracts (Python 3 typing)."""
from typing import Any, Dict, Optional, Tuple

from cgroupspy.diagnostics import analyse_contention
from cgroupspy.exporters import OpenTelemetryExporter
from cgroupspy.trees import BaseTree
from cgroupspy.v2 import HugepageView, V2Node, V2Tree
from cgroupspy.vm import VMTree


def contracts(tree: BaseTree, v2tree: V2Tree, node: V2Node,
              exporter: OpenTelemetryExporter, inventory: VMTree,
              values: Dict[str, Any]) -> None:
    root = tree.root
    tuple(tree.walk(root))
    tuple(tree.walk_up(root))
    vms: Tuple[Any, ...] = inventory.vms
    page: HugepageView = node.hugetlb["2MB"]
    page_value: Optional[int] = page.max
    returned: OpenTelemetryExporter = exporter.register()
    # Contention results are intentionally dictionaries, not report objects.
    result: Dict[str, Any] = analyse_contention(vms, interval=0.01, samples=1)
    _ = (root, page_value, returned, result, values, v2tree.root)
