"""Read-only host CPU/NUMA topology and conservative VM placement checks."""
import glob
import os
import re

try:
    string_types = (basestring,)
except NameError:
    string_types = (str,)


def _read(path, reader):
    try:
        return reader(path).strip()
    except (IOError, OSError):
        return None


def _ints(text):
    result = set()
    if not text:
        return result
    for item in text.split(','):
        item = item.strip()
        if not item:
            continue
        if '-' in item:
            left, right = item.split('-', 1)
            try:
                start, end = int(left), int(right)
                if start < 0 or end < start or end - start > 1048576:
                    continue
                result.update(range(start, end + 1))
            except ValueError:
                continue
        else:
            try:
                number = int(item)
                if number >= 0:
                    result.add(number)
            except ValueError:
                continue
    return result


class Topology(object):
    """Host topology. ``sys_root`` is the /sys/devices/system directory."""
    def __init__(self, sys_root='/sys/devices/system', reader=None):
        self.sys_root = sys_root
        self._reader = reader or self._read_file
        self.online_cpus = set()
        self.offline_cpus = set()
        self.numa_nodes = {}
        self.siblings = {}
        self.hugepages = {}
        self._discover()

    @staticmethod
    def _read_file(path):
        with open(path, 'r') as handle:
            return handle.read()

    @classmethod
    def discover(cls, sys_root='/sys/devices/system', reader=None):
        return cls(sys_root, reader)

    def _path(self, *parts):
        return os.path.join(self.sys_root, *parts)

    def _discover(self):
        self.online_cpus = _ints(_read(self._path('cpu', 'online'), self._reader))
        self.offline_cpus = _ints(_read(self._path('cpu', 'offline'), self._reader))
        if not self.online_cpus:
            # cpuN directories live beneath cpu/, not beside it.
            for path in glob.glob(self._path('cpu', 'cpu[0-9]*')):
                match = re.search(r'cpu([0-9]+)$', path)
                if match:
                    number = int(match.group(1))
                    state = _read(os.path.join(path, 'online'), self._reader)
                    if number == 0 or state == '1':
                        self.online_cpus.add(number)
                    elif state == '0':
                        self.offline_cpus.add(number)
        node_root = self._path('node')
        for path in glob.glob(os.path.join(node_root, 'node[0-9]*')):
            match = re.search(r'node([0-9]+)$', path)
            if match:
                node_id = int(match.group(1))
                self.numa_nodes[node_id] = {'cpus': _ints(_read(os.path.join(path, 'cpulist'), self._reader)),
                                            'meminfo': _read(os.path.join(path, 'meminfo'), self._reader)}
        for cpu in sorted(self.online_cpus | self.offline_cpus):
            sib = _ints(_read(self._path('cpu', 'cpu%d' % cpu, 'topology', 'thread_siblings_list'), self._reader))
            if sib:
                self.siblings[cpu] = sib
        # Do not mistake one NUMA node's pool for the host total.
        global_pool = ('/sys/kernel/mm/hugepages' if self.sys_root == '/sys/devices/system'
                       else self._path('kernel', 'mm', 'hugepages'))
        self.hugepages = self._pools(global_pool) or self._pools(self._path('hugepages'))
        for ident, node in self.numa_nodes.items():
            node['hugepages'] = self._pools(self._path('node', 'node%d' % ident, 'hugepages'))

    def _pools(self, root):
        pools = {}
        for path in glob.glob(os.path.join(root, 'hugepages-*')):
            match = re.search(r'hugepages-([0-9]+)kB$', path)
            if not match:
                continue
            record = pools[int(match.group(1)) * 1024] = {}
            for key in ('nr_hugepages', 'free_hugepages', 'resv_hugepages', 'surplus_hugepages'):
                value = _read(os.path.join(path, key), self._reader)
                try:
                    record[key] = int(value) if value is not None else None
                except ValueError:
                    record[key] = None
        return pools

    def to_dict(self):
        return {'online_cpus': sorted(self.online_cpus), 'offline_cpus': sorted(self.offline_cpus),
                'numa_nodes': dict((str(k), {'cpus': sorted(v['cpus']), 'meminfo': v['meminfo'], 'hugepages': dict((str(n), p) for n, p in v['hugepages'].items())}) for k, v in self.numa_nodes.items()),
                'smt_siblings': dict((str(k), sorted(v)) for k, v in self.siblings.items()),
                'hugepages': dict((str(k), v) for k, v in self.hugepages.items())}

    @staticmethod
    def _mask(value):
        if value is None:
            return None
        if isinstance(value, (set, frozenset, list, tuple)):
            try:
                return set(int(x) for x in value)
            except (TypeError, ValueError):
                return None
        if isinstance(value, string_types):
            return _ints(value)
        return None

    @staticmethod
    def _get(obj, *names):
        for name in names:
            if isinstance(obj, dict) and name in obj:
                return obj[name]
            try:
                value = getattr(obj, name)
                return value() if callable(value) else value
            except (AttributeError, IOError, OSError, KeyError):
                continue
        return None

    @classmethod
    def _native_masks(cls, node):
        """Read masks from native cgroupspy v1 NodeVM or v2 V2Node."""
        if node is None:
            return {}
        result = {}
        try:
            cpuset = getattr(node, 'cpuset')
            for key, names in (('requested_cpus', ('cpus',)), ('effective_cpus', ('cpus_effective',)),
                               ('requested_mems', ('mems',)), ('effective_mems', ('mems_effective',))):
                for name in names:
                    try:
                        result[key] = getattr(cpuset, name)
                        break
                    except (AttributeError, IOError, OSError):
                        continue
        except (AttributeError, IOError, OSError):
            # No cpuset controller is exposed by this hierarchy.
            return {}
        return result

    def _vm_masks(self, vm):
        masks = self._native_masks(self._get(vm, 'node'))
        for key, aliases in (('requested_cpus', ('requested_cpus', 'cpuset_cpus', 'cpus')),
                             ('effective_cpus', ('effective_cpus', 'cpuset_cpus_effective')),
                             ('requested_mems', ('requested_mems', 'cpuset_mems', 'mems')),
                             ('effective_mems', ('effective_mems', 'cpuset_mems_effective'))):
            value = self._get(vm, *aliases)
            if value is not None:
                masks[key] = value
        return masks

    def _check_masks(self, name, masks, label, findings):
        requested = self._mask(masks.get('requested_cpus'))
        effective = self._mask(masks.get('effective_cpus'))
        def add(code, message, **extra):
            item = {'code': code, 'message': message, 'severity': 'warning', 'vm': name, 'scope': label}
            item.update(extra)
            findings.append(item)
        if requested is not None:
            offline = requested - self.online_cpus if self.online_cpus else set()
            if offline:
                add('offline_cpu_pinning', 'Requested CPU mask includes CPUs not online in this topology.', cpus=sorted(offline))
            if effective is not None and requested and not effective:
                add('empty_effective_cpu_mask', 'Requested CPUs have an empty effective CPU mask.')
            elif effective is not None and requested and not requested.issubset(effective):
                add('effective_cpu_mask_restricted', 'Effective CPU mask is narrower than requested placement.', requested=sorted(requested), effective=sorted(effective))
        elif effective == set():
            add('empty_effective_cpu_mask', 'Effective CPU mask is explicitly empty.')
        requested_mems = self._mask(masks.get('requested_mems'))
        effective_mems = self._mask(masks.get('effective_mems'))
        mask = effective_mems if effective_mems is not None else requested_mems
        if mask and self.numa_nodes:
            cpus = effective if effective is not None else requested
            local = set(idx for idx, node in self.numa_nodes.items()
                        if cpus and node['cpus'].intersection(cpus))
            if local and local.isdisjoint(mask) and mask.issubset(set(self.numa_nodes)):
                add('remote_numa_mask', 'No allowed memory node is local to the CPU mask.',
                    cpu_nodes=sorted(local), memory_nodes=sorted(mask))
            unknown = mask - set(self.numa_nodes)
            if unknown:
                add('unknown_numa_mems', 'Memory-node mask names nodes absent from host topology.', nodes=sorted(unknown))

    def check(self, vm):
        findings = []
        name = self._get(vm, 'name') or 'vm'
        masks = self._vm_masks(vm)
        self._check_masks(name, masks, 'vm', findings)
        placement = self._mask(self._get(vm, 'numa_mems', 'numa_nodes'))
        allowed = self._mask(masks.get('effective_mems'))
        if allowed is None:
            allowed = self._mask(masks.get('requested_mems'))
        if placement is not None and allowed is not None and placement and not placement.issubset(allowed):
            findings.append({'code': 'numa_mems_mismatch', 'message': 'NUMA placement nodes are outside the requested/effective memory-node mask.', 'severity': 'warning', 'placement': sorted(placement), 'allowed': sorted(allowed)})
        for group_name in ('vcpus_by_id', 'iothreads_by_id'):
            groups = self._get(vm, group_name)
            if isinstance(groups, dict):
                items = groups.items()
            elif groups:
                items = enumerate(groups)
            else:
                items = []
            for ident, node in items:
                child_masks = self._native_masks(node)
                if child_masks:
                    self._check_masks(name, child_masks, '%s:%s' % (group_name, ident), findings)
        emulator = self._get(vm, 'emulator')
        child_masks = self._native_masks(emulator)
        if child_masks:
            self._check_masks(name, child_masks, 'emulator', findings)
        return findings

    def check_all(self, vms):
        findings = []
        occupied = {}
        for index, vm in enumerate(vms):
            name = self._get(vm, 'name') or str(index)
            findings.extend(self.check(vm))
            masks = self._vm_masks(vm)
            explicit = self._mask(masks.get('requested_cpus')) or set()
            pins = {}
            for ident, node in (self._get(vm, 'vcpus_by_id') or {}).items():
                requested = self._mask(self._native_masks(node).get('requested_cpus'))
                if requested and len(requested) == 1:
                    cpu = next(iter(requested))
                    pins.setdefault(cpu, []).append(ident)
            for cpu, ids in sorted(pins.items()):
                if len(ids) > 1:
                    findings.append({'code': 'overlapping_vcpu_pins', 'severity': 'warning',
                                     'message': 'Multiple vCPUs are pinned to a single logical CPU.',
                                     'vm': name, 'cpu': cpu, 'vcpu_ids': sorted(ids)})
            # Count each guest once per CPU, not once for every descendant too.
            for cpu in explicit | set(pins):
                occupied.setdefault(cpu, []).append(name)
        for cpu, names in sorted(occupied.items()):
            if len(names) > 1:
                findings.append({'code': 'overlapping_cpu_placement', 'severity': 'info',
                                 'message': 'Guest CPU masks overlap; shared pools may be intentional.',
                                 'cpu': cpu, 'vms': sorted(names)})
        return findings
