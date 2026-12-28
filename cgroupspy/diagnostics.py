"""Conservative, read-only VM resource diagnostics."""
from __future__ import absolute_import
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
    if value <= 0 or value != value or value == float('inf') or value == float('-inf') or value > 60:
        raise ValueError('interval must be greater than zero and at most 60 seconds')
    return value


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


def analyse_contention(vms, interval=0.25):
    """Compare guests sampled in two rounds around exactly one shared wait."""
    interval = _interval(interval)
    vms = list(vms)
    before = []
    live = []
    for vm in vms:
        try:
            before.append(snapshot(vm)); live.append(vm)
        except (IOError, OSError, RuntimeError, ValueError):
            continue
    time.sleep(interval)
    reports = []
    for vm, old in zip(live, before):
        try:
            new = snapshot(vm)
            reports.append(DiagnosticReport(vm, old, new, new.delta(old)))
        except (IOError, OSError, RuntimeError, ValueError):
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
    throttled = [r.name for r in reports if (r.delta.get('throttled_periods_pct') or 0) > 0]
    findings = [finding]
    findings.extend(placement)
    if throttled:
        findings.append({'code': 'observed_throttling', 'severity': 'info', 'guests': throttled,
                         'message': 'Throttling was observed; shared CPU placement is reported separately and does not establish causation.'})
    return {'interval_seconds': interval, 'reports': [r.to_dict() for r in reports],
            'findings': findings, 'io_by_device': by_device, 'rankings': rankings,
            'skipped_guests': len(vms) - len(reports),
            'aggregate_note': 'Per-device sums are measured across the shared window; missing values are omitted, not fabricated.',
            'topology': topology.to_dict()}
