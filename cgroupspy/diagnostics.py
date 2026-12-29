"""Conservative, read-only VM resource diagnostics."""
from __future__ import absolute_import
import math
import re
import time

from .metrics import snapshot
from .topology import Topology


def _interval(value):
    if value is None:
        return 0.25
    if isinstance(value, bool):
        raise ValueError('interval must be a finite positive number')
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError('interval must be a finite positive number')
    if math.isnan(value) or math.isinf(value) or not 0 < value <= 60:
        raise ValueError('interval must be greater than zero and at most 60 seconds')
    return value


def _throttled_vcpus(delta):
    return dict((idx, pct) for idx, pct in delta.get('vcpu_throttled_periods_pct', {}).items()
                if pct is not None and pct > 0)


class DiagnosticReport(object):
    def __init__(self, vm, before, after, delta):
        self.name = vm.name
        self.uuid = getattr(vm, 'uuid', None)
        self.raw_path = getattr(vm, 'raw_path', None)
        self.version = vm.version
        self.before = before.to_dict()
        self.after = after.to_dict()
        self.delta = delta
        self.findings = self._findings()

    def _findings(self):
        d, a = self.delta, self.after
        out = []
        def add(code, severity, message, evidence=None, interpretation=None):
            out.append({'code': code, 'severity': severity, 'message': message,
                        'evidence': evidence or {}, 'interpretation': interpretation or 'observed evidence; not proof of cause'})
        cpu = d.get('cpu_cores')
        entitlement = a.get('cpu', {}).get('entitlement_cores')
        throttle = d.get('throttled_periods_pct')
        if cpu is not None:
            add('cpu_usage', 'info', 'CPU consumption measured over the sampling interval.', {'cores': cpu})
        if throttle is not None and throttle > 0:
            add('cpu_throttling', 'warning' if throttle >= 10 else 'info', 'Some CPU periods were throttled.',
                {'throttled_periods_pct': throttle, 'entitlement_cores': entitlement})
        children = _throttled_vcpus(d)
        if children:
            add('vcpu_throttling', 'warning' if max(children.values()) >= 10 else 'info',
                'Individual vCPU groups were throttled.', {'throttled_periods_pct': children})
        mem = a.get('memory', {})
        current, maximum = mem.get('current_bytes'), mem.get('max_bytes')
        if current is not None:
            ev = {'current_bytes': current, 'max_bytes': maximum}
            if maximum is not None and maximum > 0:
                ev['limit_fraction'] = float(current) / maximum
                if current >= maximum * .9:
                    add('memory_near_limit', 'warning', 'Memory use is near the configured limit.', ev)
        oom = d.get('oom_kills')
        if oom is not None and oom > 0:
            add('oom_kills', 'warning', 'OOM kill counter increased during sampling.', {'new_kills': oom})
        pressure = a.get('pressure', {})
        for kind, rows in pressure.items():
            if not rows:
                continue
            some = rows.get('some', {})
            avg = some.get('avg10')
            if avg is not None and avg >= 10:
                add('pressure_'+kind, 'warning', 'Elevated {} pressure is present.'.format(kind), {'some_avg10_pct': avg})
        rates = d
        for field in ('io_read_bytes_per_sec', 'io_write_bytes_per_sec', 'io_read_iops', 'io_write_iops'):
            if rates.get(field) is not None:
                add('io_activity', 'info', 'I/O activity was measured.', {field: rates[field]})
                break
        av = a.get('availability', {})
        for key, state in av.items():
            if state in ('denied', 'error'):
                add('metric_'+key, 'warning', 'Metric {} is {} and was not treated as zero.'.format(key, state), {'availability': state})
        if d.get('generation_stable') is False:
            add('invalid_interval', 'warning', 'Sampling interval or cgroup identity was not stable; rates are unavailable.')
        if not out:
            add('no_signal', 'info', 'No diagnostic signal was established from available samples.')
        return out

    def summary(self):
        codes = [f['code'] for f in self.findings]
        warnings = sum(1 for f in self.findings if f['severity'] == 'warning')
        return u'{}: {} finding(s), {} warning(s): {}'.format(self.name, len(codes), warnings, u', '.join(codes))

    def to_dict(self):
        return {'name': self.name, 'uuid': self.uuid, 'raw_path': self.raw_path, 'version': self.version,
                'summary': self.summary(), 'findings': self.findings, 'delta': self.delta,
                'snapshot': self.after}


def _pair(vm, interval, first=None):
    before = first if first is not None else snapshot(vm)
    if first is None:
        time.sleep(interval)
    after = snapshot(vm)
    return DiagnosticReport(vm, before, after, after.delta(before))


def diagnose(vm, interval=None):
    """Take two samples and return an evidence-based report."""
    return _pair(vm, _interval(interval))


def _numa_report(vm, report, topology, identity):
    """Return one measured NUMA category in bytes, or no row if evidence is weak."""
    native = getattr(getattr(vm, 'node', None), 'memory', None)
    stat = getattr(native, 'numa_stat') if native is not None else None
    if callable(stat):
        stat = stat()
    if not isinstance(stat, dict) or not topology.numa_nodes:
        return None, False
    try:
        masks = topology._vm_masks(vm)
        allowed = topology._mask(masks.get('effective_mems'))
        if allowed is None:
            allowed = topology._mask(masks.get('requested_mems'))
        cpus = topology._mask(masks.get('effective_cpus'))
        if cpus is None:
            cpus = topology._mask(masks.get('requested_cpus'))
    except (IOError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
        allowed, cpus = None, None
    cpu_nodes = set(n for n, node in topology.numa_nodes.items() if cpus and node['cpus'] & cpus)
    category_row = next(((k, stat[k]) for k in ('anon', 'file', 'kernel') if isinstance(stat.get(k), dict)), None)
    if category_row is None:
        return None, False
    category, values = category_row
    amounts = {}
    for key, value in values.items():
        if re.match(r'^N[0-9]+$', key):
            try:
                number = int(value)
                if number >= 0:
                    amounts[int(key[1:])] = number
            except (TypeError, ValueError, OverflowError):
                # An unreadable node is not evidence of zero usage.
                continue
    known = set(amounts) & set(topology.numa_nodes)
    local = known & cpu_nodes
    outside_allowed = allowed is not None and any(amounts[n] > 0 for n in known - allowed)
    outside_local = bool(cpu_nodes) and any(amounts[n] > 0 for n in known - cpu_nodes)
    mapped_cpus = set().union(*(node['cpus'] for node in topology.numa_nodes.values())) if topology.numa_nodes else set()
    trustworthy_cpu_map = bool(cpus) and cpus.issubset(mapped_cpus)
    trustworthy_nodes = set(amounts).issubset(set(topology.numa_nodes))
    remote = sum(amounts[n] for n in known - cpu_nodes) if trustworthy_cpu_map and trustworthy_nodes else None
    total = sum(amounts.values())
    largest = max(amounts.values()) if amounts else None
    remote_fraction = (float(remote) / total if remote is not None and total > 0 else None)
    misplaced = outside_allowed or outside_local
    return ({'guest': identity(report), 'source': category,
             'bytes_by_node': dict((str(k), amounts[k]) for k in sorted(amounts)),
             'total_bytes': total,
             'largest_node_bytes': largest,
             'largest_node_share': float(largest) / total if largest is not None and total > 0 else None,
             'allowed_memory_nodes': sorted(allowed) if allowed is not None else None,
             'cpu_local_nodes': sorted(cpu_nodes), 'remote_bytes_from_cpu_nodes': remote,
             'remote_fraction_from_cpu_nodes': remote_fraction,
             'status': 'measured_remote_placement' if misplaced else ('measured_locality' if local else 'unknown')}, misplaced)


def _window_pressure(delta):
    """Require material stall time and demand in a single valid window."""
    elapsed = delta.get('interval_seconds')
    stalls = delta.get('pressure_stall_deltas_usec', {}).get('cpu', {}).get('some')
    demand = delta.get('cpu_cores')
    entitlement = delta.get('cpu_entitlement_cores')
    if entitlement is None:
        entitlement = delta.get('cpu_pinned_capacity_cores')
    if (delta.get('generation_stable') is not True or elapsed is None or elapsed <= 0 or
            stalls is None or demand is None or entitlement is None or entitlement <= 0):
        return None
    # PSI stall time is a percentage of one task's elapsed time; require >=10%.
    ratio = float(stalls) / (elapsed * 1000000.0)
    return ratio >= .10 and demand >= entitlement * .90


def _window_starvation(delta):
    """Strong repeated PSI full stalls below known capacity, without throttling."""
    elapsed = delta.get('interval_seconds')
    stalls = delta.get('pressure_stall_deltas_usec', {}).get('cpu', {}).get('full')
    demand = delta.get('cpu_cores')
    capacity = delta.get('cpu_entitlement_cores')
    if capacity is None:
        capacity = delta.get('cpu_pinned_capacity_cores')
    periods = delta.get('counter_deltas', {}).get('cpu_periods')
    throttled = delta.get('counter_deltas', {}).get('throttled_periods')
    if (delta.get('generation_stable') is not True or delta.get('capacity_stable') is not True or
            elapsed is None or elapsed <= 0 or stalls is None or demand is None or
            capacity is None or capacity <= 0 or periods is None or periods <= 0 or throttled != 0):
        return None
    # When child indices are present, unknown and positive intervals both fail closed.
    child_rates = delta.get('vcpu_throttled_periods_pct', {})
    if any(value is None or value != 0 for value in child_rates.values()):
        return None
    ratio = float(stalls) / (elapsed * 1000000.0)
    return ratio >= .10 and demand < capacity * .90


def analyse_contention(vms, interval=0.25, samples=1):
    """Compare guests in a shared window; opt-in ``samples`` adds bounded windows."""
    interval = _interval(interval)
    if isinstance(samples, bool) or not isinstance(samples, int) or (samples != 1 and not 2 <= samples <= 10):
        raise ValueError('samples must be 1 (default) or an integer from 2 through 10')
    # The historical one-window call remains the default and backwards compatible.
    sustained = samples != 1
    if not sustained:
        samples = 2
    vms = list(vms)
    before = []
    live = []
    for vm in vms:
        try:
            before.append(snapshot(vm)); live.append(vm)
        except (IOError, OSError, RuntimeError, ValueError):
            continue
    initial = dict((id(vm), old) for vm, old in zip(live, before))
    def capacity_signature(vm, sample):
        cpu = sample.to_dict().get('cpu', {})
        quota = cpu.get('entitlement_cores')
        if quota is not None:
            return ('quota', quota)
        try:
            masks = Topology._native_masks(getattr(vm, 'node', None))
            pinned = Topology._mask(masks.get('effective_cpus'))
            if pinned is None:
                pinned = Topology._mask(masks.get('requested_cpus'))
            return ('mask', tuple(sorted(pinned))) if pinned else None
        except (IOError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
            return None
    capacities = dict((id(vm), [capacity_signature(vm, old)]) for vm, old in zip(live, before)) if sustained else {}
    reports = []
    histories = dict((id(vm), []) for vm in live) if sustained else {}
    old_samples = before
    rounds = samples - 1 if sustained else 1
    for _ in range(rounds):
        time.sleep(interval)
        next_samples = []
        next_live = []
        for vm, old in zip(live, old_samples):
            try:
                new = snapshot(vm)
                if sustained:
                    capacities[id(vm)].append(capacity_signature(vm, new))
                delta = new.delta(old)
                if new.to_dict().get('generation') != initial[id(vm)].to_dict().get('generation'):
                    delta['generation_stable'] = False
                signature = capacities[id(vm)][-1] if sustained else None
                delta['cpu_entitlement_cores'] = signature[1] if signature and signature[0] == 'quota' else None
                delta['cpu_pinned_capacity_cores'] = float(len(signature[1])) if signature and signature[0] == 'mask' else None
                delta['capacity_stable'] = (signature is not None and signature == capacities[id(vm)][-2])
                if sustained:
                    histories[id(vm)].append(delta)
                next_live.append(vm); next_samples.append(new)
            except (IOError, OSError, RuntimeError, ValueError):
                continue
        live, old_samples = next_live, next_samples
    report_by_id = {}
    for vm, old in zip(live, old_samples):
        try:
            report = DiagnosticReport(vm, initial[id(vm)], old, old.delta(initial[id(vm)]))
            reports.append(report)
            report_by_id[id(vm)] = report
        except (KeyError, IndexError):
            continue
    active = [r for r in reports if r.delta.get('cpu_cores') is not None and r.delta['cpu_cores'] > 0]
    finding = {'code': 'shared_window_cpu_overlap', 'severity': 'info', 'message': 'Multiple guests consumed CPU in the same sampling window.' if len(active) > 1 else 'No multi-guest CPU overlap was established in this window.',
               'guests': [r.name for r in active], 'interpretation': 'Temporal overlap is not evidence that one guest caused another guest contention.'}
    by_device = {}
    ranked = []
    def identity(report):
        return report.uuid or report.raw_path or report.name
    for report in reports:
        ranked.append({'guest': identity(report), 'name': report.name,
                       'cpu_cores': report.delta.get('cpu_cores'),
                       'throttled_periods_pct': report.delta.get('throttled_periods_pct'),
                       'memory_current_bytes': report.delta.get('memory_current_bytes'),
                       'io_read_bytes_per_sec': report.delta.get('io_read_bytes_per_sec'),
                       'io_write_bytes_per_sec': report.delta.get('io_write_bytes_per_sec')})
        for device, rates in (report.delta.get('io_devices') or {}).items():
            entry = by_device.setdefault(device, {'guests': [], 'partial': False})
            entry['guests'].append(identity(report))
            for key in ('read_bytes_per_sec', 'write_bytes_per_sec', 'read_iops', 'write_iops'):
                if rates.get(key) is None:
                    entry['partial'] = True
                    entry.setdefault(key, None)
                else:
                    entry[key] = (entry.get(key) or 0) + rates[key]
    rankings = {}
    for key in ('cpu_cores', 'memory_current_bytes', 'io_read_bytes_per_sec', 'io_write_bytes_per_sec'):
        rankings[key] = sorted(({'guest': r['guest'], 'value': r[key]} for r in ranked
                                 if r[key] is not None), key=lambda row: -row['value'])
    topology = Topology.discover()
    placement = topology.check_all(live)
    throttled = [r.name for r in reports if (r.delta.get('throttled_periods_pct') or 0) > 0
                 or _throttled_vcpus(r.delta)]
    findings = [finding]
    findings.extend(placement)
    sustained_rows = []
    if sustained:
        for vm in live:
            report = report_by_id.get(id(vm))
            if report is None:
                continue
            windows = histories.get(id(vm), [])
            cpu_pressure = [d.get('pressure_stall_deltas_usec', {}).get('cpu', {}).get('some') for d in windows]
            cpu_use = [d.get('cpu_cores') for d in windows]
            entitlements = [d.get('cpu_entitlement_cores') or d.get('cpu_pinned_capacity_cores') for d in windows]
            capacity_history = capacities.get(id(vm), [])
            valid = (len(windows) == rounds and len(capacity_history) == rounds + 1
                     and all(item is not None and item == capacity_history[0] for item in capacity_history)
                     and all(d.get('generation_stable') is True for d in windows)
                     and bool(entitlements) and entitlements[0] is not None
                     and all(value == entitlements[0] for value in entitlements)
                     and report.delta.get('generation_stable') is True)
            qualified = [_window_pressure(d) for d in windows]
            starvation_qualified = [_window_starvation(d) for d in windows]
            risk = valid and len(qualified) >= 2 and all(value is True for value in qualified)
            entitlement = entitlements[0] if entitlements else None
            starvation = valid and len(starvation_qualified) >= 2 and all(value is True for value in starvation_qualified)
            sustained_rows.append({'guest': identity(report), 'valid_windows': sum(1 for d in windows if d.get('generation_stable') is True),
                'requested_windows': rounds, 'cpu_some_stall_deltas_usec': cpu_pressure,
                'cpu_full_stall_deltas_usec': [d.get('pressure_stall_deltas_usec', {}).get('cpu', {}).get('full') for d in windows],
                'cpu_cores': cpu_use, 'capacity_cores': entitlement,
                'qualified_windows': sum(1 for value in qualified if value is True),
                'starvation_qualified_windows': sum(1 for value in starvation_qualified if value is True),
                'starvation_status': 'measured_cpu_starvation_risk' if starvation else ('unknown' if not valid or any(value is None for value in starvation_qualified) else 'not_established'),
                'status': 'sustained_pressure_and_demand_observed' if risk else ('unknown' if not valid or entitlement is None or any(value is None for value in qualified) else 'not_established')})
            if risk:
                findings.append({'code': 'sustained_cpu_pressure_risk', 'severity': 'warning', 'guest': identity(report),
                    'message': 'Repeated CPU stall deltas coincided with CPU use near the configured cgroup entitlement.',
                    'interpretation': 'Evidence of sustained pressure risk within this cgroup; does not establish host saturation or another guest as cause.'})
            if starvation:
                findings.append({'code': 'sustained_cpu_starvation_risk', 'severity': 'warning', 'guest': identity(report),
                    'message': 'Repeated significant CPU full-stall deltas occurred below stable known capacity without observed quota throttling.',
                    'interpretation': 'A conservative starvation signal only; it does not identify another VM or establish cause.'})
    numa = []
    if sustained:
        for vm in live:
            report = report_by_id.get(id(vm))
            if report is None:
                continue
            try:
                row, misplaced = _numa_report(vm, report, topology, identity)
                if row is not None:
                    numa.append(row)
                if misplaced:
                    findings.append({'code':'measured_numa_remote_placement','severity':'info','guest':identity(report),
                        'message':'memory.numa_stat reports non-zero bytes outside a known allowed or CPU-local node set.',
                        'interpretation':'Measured placement only; amounts are bytes and placement does not prove performance impact.'})
            except (IOError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
                continue
    if throttled:
        findings.append({'code': 'observed_throttling', 'severity': 'info', 'guests': throttled,
                         'message': 'Throttling was observed; shared CPU placement is reported separately and does not establish causation.'})
    result = {'interval_seconds': interval, 'reports': [r.to_dict() for r in reports],
            'findings': findings, 'io_by_device': by_device, 'rankings': rankings,
            'skipped_guests': len(vms) - len(reports),
            'aggregate_note': 'Per-device sums are measured across the shared window; missing values are omitted, not fabricated.',
            'topology': topology.to_dict()}
    if sustained:
        result['sustained'] = sustained_rows
        result['numa'] = numa
    return result
