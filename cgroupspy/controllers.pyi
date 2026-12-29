from typing import Any, Dict, Iterable, List, Optional, Union
from .contenttypes import DeviceAccess, DeviceThrottle
from .nodes import Node
from .interfaces import BaseFileInterface
class Controller:
    node: Node
    tasks: List[int]
    procs: List[int]
    notify_on_release: bool
    clone_children: bool
    def __init__(self, node: Node) -> None: ...
    def filepath(self, filename: Union[str, bytes]) -> Union[str, bytes]: ...
    def list_interfaces(self) -> Dict[str, BaseFileInterface]: ...
    def get_interface(self, key: str) -> Optional[BaseFileInterface]: ...
    def get_property(self, filename: Union[str, bytes]) -> str: ...
    def get_content(self, key: str, strict: bool = ...) -> Any: ...
    def set_property(self, filename: Union[str, bytes], value: Any) -> int: ...
    def attach_process(self, pid: int) -> None: ...
    def attach_processes(self, pids: Iterable[int]) -> None: ...
    def attach_thread(self, tid: int) -> None: ...
    def attach_threads(self, tids: Iterable[int]) -> None: ...
class CpuController(Controller):
    cfs_period_us: int
    cfs_quota_us: int
    rt_period_us: int
    rt_runtime_us: int
    shares: int
    stat: Dict[str, int]
class CpuAcctController(Controller):
    acct_stat: Dict[str, int]
    usage: int
    usage_percpu: List[int]
class CpuSetController(Controller):
    cpus: set[int]
    mems: set[int]
    cpu_exclusive: bool
    mem_exclusive: bool
    mem_hardwall: bool
    memory_migrate: bool
    memory_pressure: bool
    memory_pressure_rate: int
    memory_pressure_enabled: bool
    memory_spread_page: bool
    memory_spread_slab: bool
    sched_load_balance: bool
    sched_relax_domain_level: int
class FreezerController(Controller):
    state: str
class MemoryController(Controller):
    failcnt: int
    memsw_failcnt: int
    limit_in_bytes: int
    soft_limit_in_bytes: int
    usage_in_bytes: int
    max_usage_in_bytes: int
    memsw_limit_in_bytes: int
    memsw_usage_in_bytes: int
    memsw_max_usage_in_bytes: int
    swappiness: int
    stat: Dict[str, int]
    use_hierarchy: bool
    force_empty: bool
    oom_control: Dict[str, Any]
    move_charge_at_immigrate: int
class DevicesController(Controller):
    allow: DeviceAccess
    deny: DeviceAccess
    list: List[DeviceAccess]
class BlkIOController(Controller):
    io_merged: int
    io_merged_recursive: int
    io_queued: int
    io_queued_recursive: int
    io_service_bytes: int
    io_service_bytes_recursive: int
    io_serviced: int
    io_serviced_recursive: int
    io_service_time: int
    io_service_time_recursive: int
    io_wait_time: int
    io_wait_time_recursive: int
    leaf_weight: int
    reset_stats: int
    throttle_read_bps_device: List[DeviceThrottle]
    throttle_read_iops_device: List[DeviceThrottle]
    throttle_write_bps_device: List[DeviceThrottle]
    throttle_write_iops_device: List[DeviceThrottle]
    weight: int
class NetClsController(Controller):
    class_id: int
class NetPrioController(Controller):
    prioidx: int
    ifpriomap: Dict[str, int]
