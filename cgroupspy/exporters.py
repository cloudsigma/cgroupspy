"""Optional Prometheus and OpenTelemetry exporters for VM snapshots.

The core package remains dependency-free.  ``prometheus_client`` and
``opentelemetry-api`` are imported only when their respective adapters are
used.  Values are read-only snapshots; no cgroup state is changed.
"""
from __future__ import absolute_import

import argparse
import hashlib
import math
import sys
import time

from .metrics import _clock, snapshot


try:
    text_type = unicode
except NameError:
    text_type = str


_PROM_PREFIX = 'cgroupspy_'


def _text(value):
    if isinstance(value, text_type):
        return value
    if isinstance(value, bytes):
        try:
            return value.decode('utf-8', 'replace')
        except TypeError:
            return str(value)
    return str(value)


def instance_label(raw_path):
    """Return a stable, pseudonymous instance label for a cgroup path."""
    value = _text(raw_path).encode('utf-8')
    return hashlib.sha256(value).hexdigest()[:32]


def _vm_list(value):
    """Normalise VM source results (dicts, inventories, and iterables)."""
    if value is None:
        return []
    if hasattr(value, 'vms'):
        value = value.vms
    if hasattr(value, 'values'):
        value = value.values()
    return list(value)


class _OwnedInventory(object):
    """Own and close a discovery made by this exporter only."""
    def __init__(self, inventory):
        self.inventory = inventory

    def __enter__(self):
        return self.inventory

    def __exit__(self, *args):
        self.inventory.close()


def _discover_source(root_path, version):
    """Build one-shot discovery using the additive VMTree API, lazily."""
    def source():
        from .vm import VMTree
        # The exporter owns this newly-created tree and keeps it alive while
        # every VM in the collection is sampled.  Caller-owned inventories are
        # never implicitly closed.
        return _OwnedInventory(VMTree.discover(root_path=root_path, version=version))
    return source


def _source_call(source):
    if callable(source):
        return source()
    return source


def _sample_vm(vm):
    """Return a JSON-safe snapshot and its private instance label."""
    data = snapshot(vm).to_dict()
    # raw_path is retained in the private snapshot only; exporters never emit it.
    return data, instance_label(data.get('raw_path', '/'))


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(value) or math.isinf(value):
        return None
    return value


def _counter_value(data, key):
    return _number(data.get('counters', {}).get(key))


def _sample_inventory(inventory):
    errors = 0
    result = []
    seen = set()
    try:
        vms = _vm_list(inventory)
    except Exception:
        return [], 1
    for vm in vms:
        try:
            sample = _sample_vm(vm)
            if sample[1] in seen:
                continue
            seen.add(sample[1])
            result.append(sample)
        except Exception:
            # Cgroup disappearance, permission errors, and malformed files are
            # isolated to that VM.  Error text may contain guest data, so never
            # expose it as a label or metric label.
            errors += 1
    return result, errors


def _iter_samples(source):
    """Sample while exporter-owned discovery remains open.

    The third return value marks a terminal source/discovery failure.  It lets
    one-shot callers fail non-zero without turning a per-VM disappearance into
    a process failure.
    """
    try:
        value = _source_call(source)
    except Exception:
        return [], 1, True
    if isinstance(value, _OwnedInventory):
        try:
            with value as inventory:
                samples, errors = _sample_inventory(inventory)
            return samples, errors, False
        except Exception:
            return [], 1, True
    samples, errors = _sample_inventory(value)
    return samples, errors, False


def _series(samples, errors):
    """Produce the same typed series for the optional registry and text output."""
    families = {}

    def add(kind, name, help_text, labels, value):
        number = _number(value)
        if number is not None:
            families.setdefault(name, (kind, help_text, []))[2].append((labels, number))

    def gauge(name, help_text, labels, value):
        add('gauge', name, help_text, labels, value)

    def counter(name, help_text, labels, value):
        add('counter', name, help_text, labels, value)

    for data, instance in samples:
        labels = {'instance': instance}
        cpu = data.get('cpu') or {}
        memory = data.get('memory') or {}
        for name, key, help_text in (
                ('cpu_usage_seconds_total', 'cpu_usage_seconds', 'Cgroup CPU time consumed in seconds.'),
                ('cpu_periods_total', 'cpu_periods', 'Cgroup CPU scheduling periods.'),
                ('cpu_throttled_periods_total', 'throttled_periods', 'Cgroup CPU periods throttled.'),
                ('memory_oom_kills_total', 'oom_kills', 'Cgroup memory OOM kills.')):
            value = _counter_value(data, key)
            if value is not None:
                counter(_PROM_PREFIX + name, help_text, labels, value)
        throttled = _number(cpu.get('throttled_usec'))
        if throttled is not None:
            counter(_PROM_PREFIX + 'cpu_throttled_seconds_total',
                    'Cgroup CPU throttled time in seconds.', labels, throttled / 1000000.0)
        for name, key, help_text in (
                ('memory_current_bytes', 'current_bytes', 'Current cgroup memory usage in bytes.'),
                ('memory_limit_bytes', 'max_bytes', 'Configured cgroup memory limit in bytes.')):
            value = _number(memory.get(key))
            if value is not None:
                gauge(_PROM_PREFIX + name, help_text, labels, value)
        entitlement = _number(cpu.get('entitlement_cores'))
        if entitlement is not None:
            gauge(_PROM_PREFIX + 'cpu_entitlement_cores', 'CPU entitlement in cores.', labels, entitlement)
        throttle_pct = _number(cpu.get('throttled_periods_pct'))
        if throttle_pct is not None:
            gauge(_PROM_PREFIX + 'cpu_throttled_periods_percent',
                  'Percentage of CPU periods throttled.', labels, throttle_pct)

        for device, values in (data.get('io', {}).get('devices', {}) or {}).items():
            dlabels = {'instance': instance, 'device': _text(device)}
            for suffix, key, help_text in (
                    ('read_bytes_total', 'rbytes', 'Cgroup device bytes read.'),
                    ('write_bytes_total', 'wbytes', 'Cgroup device bytes written.'),
                    ('read_operations_total', 'rios', 'Cgroup device read operations.'),
                    ('write_operations_total', 'wios', 'Cgroup device write operations.')):
                value = _number(values.get(key))
                if value is not None:
                    counter(_PROM_PREFIX + 'io_' + suffix, help_text, dlabels, value)
        for resource, rows in (data.get('pressure', {}) or {}).items():
            for stall_type, values in (rows or {}).items():
                value = _number((values or {}).get('total'))
                if value is not None:
                    plabels = {'instance': instance, 'resource': _text(resource),
                               'stall': _text(stall_type)}
                    counter(_PROM_PREFIX + 'pressure_stall_seconds_total',
                            'Cgroup pressure stall time in seconds.', plabels,
                            value / 1000000.0)
    gauge(_PROM_PREFIX + 'collection_errors', 'VM snapshots skipped during this collection.', {}, errors)
    return families


def _prometheus_families(samples, errors):
    from prometheus_client.core import GaugeMetricFamily, CounterMetricFamily
    for name, (kind, help_text, observations) in sorted(_series(samples, errors).items()):
        labels = sorted(observations[0][0])
        factory = CounterMetricFamily if kind == 'counter' else GaugeMetricFamily
        family = factory(name, help_text, labels=labels)
        for values, value in observations:
            family.add_metric([values[k] for k in labels], value)
        yield family


def _exposition(samples, errors):
    """Render Prometheus text format 0.0.4 for a one-shot/cron collection."""
    def escape(label):
        return _text(label).replace('\\', '\\\\').replace('\n', '\\n').replace('"', '\\"')
    lines = []
    for name, (kind, help_text, observations) in sorted(_series(samples, errors).items()):
        lines.append(u'# HELP {} {}'.format(name, help_text))
        lines.append(u'# TYPE {} {}'.format(name, kind))
        for values, value in observations:
            pairs = [u'{}="{}"'.format(k, escape(v)) for k, v in sorted(values.items())]
            labels = u'{' + u','.join(pairs) + u'}' if pairs else u''
            lines.append(u'{}{} {}'.format(name, labels, value))
    return u'\n'.join(lines) + u'\n'


class PrometheusCollector(object):
    """Custom collector refreshing a VM source on every Prometheus scrape."""
    def __init__(self, vm_source):
        if not callable(vm_source) and vm_source is None:
            raise TypeError('vm_source must be callable or an iterable')
        self.vm_source = vm_source
        self.last_errors = 0
        self.last_source_error = False

    def collect(self):
        samples, errors, source_error = _iter_samples(self.vm_source)
        self.last_errors = errors
        self.last_source_error = source_error
        for family in _prometheus_families(samples, errors):
            yield family


def _otel_observation(value, attributes):
    try:
        from opentelemetry.metrics import Observation
        return Observation(value, attributes=attributes)
    except ImportError:
        return (value, attributes)


class _BatchSampler(object):
    """Short-lived scrape cache shared by all callbacks in one SDK cycle."""
    def __init__(self, source):
        self.source = source
        self._at = None
        self._samples = []
        self._errors = 0

    def get(self):
        now = _clock()
        # SDKs invoke observable callbacks back-to-back.  This bounded cache
        # prevents a full inventory rescan per instrument while still tracking
        # churn on the next scrape (and avoids retaining VM handles).
        if self._at is None or now - self._at >= 0.1:
            self._samples, self._errors, _ = _iter_samples(self.source)
            self._at = _clock()
        return self._samples


class OpenTelemetryExporter(object):
    """Register observable gauges and counters on a caller-provided meter."""
    def __init__(self, meter, vm_source):
        if meter is None:
            raise TypeError('meter is required')
        self.meter = meter
        self.vm_source = vm_source
        self._instruments = []
        self._batch = _BatchSampler(vm_source)

    def _callback(self, extractor):
        def callback(options=None):
            result = []
            for data, instance in self._batch.get():
                value, attrs = extractor(data, instance)
                if value is not None:
                    result.append(_otel_observation(value, attrs))
            return result
        return callback

    def _register(self, method, name, description, extractor):
        instrument = getattr(self.meter, method)(name, callbacks=[self._callback(extractor)],
                                                  description=description)
        self._instruments.append(instrument)

    def register(self):
        self._register('create_observable_gauge', _PROM_PREFIX + 'memory_current_bytes',
                       'Current cgroup memory usage in bytes.',
                       lambda d, i: (_number((d.get('memory') or {}).get('current_bytes')),
                                     {'instance': i}))
        self._register('create_observable_gauge', _PROM_PREFIX + 'memory_limit_bytes',
                       'Configured cgroup memory limit in bytes.',
                       lambda d, i: (_number((d.get('memory') or {}).get('max_bytes')),
                                     {'instance': i}))
        metrics = (
            ('create_observable_counter', 'cpu_usage_seconds_total', 'cpu_usage_seconds'),
            ('create_observable_counter', 'cpu_periods_total', 'cpu_periods'),
            ('create_observable_counter', 'cpu_throttled_periods_total', 'throttled_periods'),
            ('create_observable_counter', 'cpu_throttled_seconds_total', 'throttled_usec'),
            ('create_observable_counter', 'memory_oom_kills_total', 'oom_kills'),
        )
        for method, suffix, key in metrics:
            def extract(data, instance, key=key):
                if key == 'throttled_usec':
                    value = _number((data.get('cpu') or {}).get(key))
                    value = value / 1000000.0 if value is not None else None
                else:
                    value = _counter_value(data, key)
                return value, {'instance': instance}
            self._register(method, _PROM_PREFIX + suffix, suffix, extract)
        def pressure(data, instance):
            result = []
            for resource, rows in (data.get('pressure', {}) or {}).items():
                for stall, values in (rows or {}).items():
                    value = _number((values or {}).get('total'))
                    if value is not None:
                        result.append(_otel_observation(value / 1000000.0,
                                                       {'instance': instance,
                                                        'resource': _text(resource),
                                                        'stall': _text(stall)}))
            return result, None
        def pressure_callback(options=None):
            result = []
            for data, instance in self._batch.get():
                values, _ = pressure(data, instance)
                result.extend(values)
            return result
        instrument = self.meter.create_observable_counter(
            _PROM_PREFIX + 'pressure_stall_seconds_total', callbacks=[pressure_callback],
            description='Cgroup pressure stall time in seconds.')
        self._instruments.append(instrument)
        for suffix, key in (('read_bytes_total', 'rbytes'), ('write_bytes_total', 'wbytes'),
                            ('read_operations_total', 'rios'), ('write_operations_total', 'wios')):
            def extract_io(data, instance, key=key):
                result = []
                for device, values in (data.get('io', {}).get('devices', {}) or {}).items():
                    value = _number(values.get(key))
                    if value is not None:
                        result.append(_otel_observation(value, {'instance': instance,
                                                               'device': _text(device)}))
                return result, None
            def multi_callback(options=None, fn=extract_io):
                result = []
                for data, instance in self._batch.get():
                    values, _ = fn(data, instance)
                    result.extend(values)
                return result
            instrument = self.meter.create_observable_counter(
                _PROM_PREFIX + 'io_' + suffix, callbacks=[multi_callback], description=suffix)
            self._instruments.append(instrument)
        return self


def _validate_port(value):
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise ValueError('port must be an integer from 1 through 65535')
    if port < 1 or port > 65535:
        raise ValueError('port must be an integer from 1 through 65535')
    return port


def _validate_loopback(host):
    if host not in ('127.0.0.1', 'localhost', '::1'):
        raise ValueError('exporter listens on loopback only')
    return host


def main(argv=None):
    parser = argparse.ArgumentParser(description='Expose read-only cgroupspy VM metrics.')
    parser.add_argument('--root', default='/sys/fs/cgroup', help='cgroup root path')
    parser.add_argument('--version', type=int, choices=(1, 2), default=None)
    parser.add_argument('--host', default='127.0.0.1', help='loopback bind address')
    parser.add_argument('--port', type=_validate_port, default=9469)
    parser.add_argument('--once', action='store_true', help='print one Prometheus exposition and exit')
    args = parser.parse_args(argv)
    host = _validate_loopback(args.host)
    source = _discover_source(args.root, args.version)
    if args.once:
        samples, errors, failed = _iter_samples(source)
        if failed:
            parser.error('cgroup discovery or sampling failed')
        output = _exposition(samples, errors)
        sys.stdout.write(output.encode('utf-8') if sys.version_info[0] == 2 else output)
        return 0
    try:
        from prometheus_client import CollectorRegistry
    except ImportError:
        parser.error('HTTP serving requires the prometheus extra')
    registry = CollectorRegistry()
    registry.register(PrometheusCollector(source))
    from prometheus_client import start_http_server
    start_http_server(args.port, addr=host, registry=registry)
    while True:
        time.sleep(3600)


if __name__ == '__main__':
    main()
