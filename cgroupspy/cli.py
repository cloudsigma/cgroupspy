# -*- coding: utf-8 -*-
"""Read-only operator command line for cgroupspy."""
from __future__ import absolute_import
import argparse
import json
import sys
import time

from . import vm as vm_api
from . import metrics
from .diagnostics import diagnose, analyse_contention, _interval
from .topology import Topology
from .units import format_bytes


def _json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2)


def _resolve(inventory, selector):
    if selector is None:
        raise ValueError('--vm is required for this command')
    match = inventory.get_vm_node(selector)
    if match is None:
        raise ValueError('No VM matches the requested identity')
    return match


def _display(text):
    # Escape terminal control characters, including those in decoded systemd names.
    return json.dumps(text, ensure_ascii=True)[1:-1] if text is not None else '-'


def _human_report(report):
    data = report.to_dict()
    delta, snap = data.get('delta', {}), data.get('snapshot', {})
    mem = snap.get('memory', {})
    def amount(value):
        return 'unavailable' if value is None else format_bytes(value)
    def speed(value):
        if value is None:
            return 'unavailable'
        return '{:.2f} B/s'.format(value) if value < 1024 else format_bytes(int(round(value))) + '/s'
    def iops(key):
        value = delta.get(key)
        return 'unavailable' if value is None else '{:.2f}'.format(value)
    lines = [u'VM {} ({})'.format(_display(report.name), _display(report.raw_path)),
             u'  CPU: {} cores used; throttled periods: {}'.format(
                 'unavailable' if delta.get('cpu_cores') is None else '{:.3f}'.format(delta['cpu_cores']),
                 'unavailable' if delta.get('throttled_periods_pct') is None else '{:.2f}%'.format(delta['throttled_periods_pct'])),
             u'  Memory: {} / {}'.format(amount(mem.get('current_bytes')),
                 'unlimited' if snap.get('availability', {}).get('memory_max_bytes') == 'unlimited' else amount(mem.get('max_bytes'))),
             u'  I/O: read {}; write {}; read IOPS {}; write IOPS {}'.format(
                 speed(delta.get('io_read_bytes_per_sec')), speed(delta.get('io_write_bytes_per_sec')),
                 iops('io_read_iops'), iops('io_write_iops'))]
    pressure = snap.get('pressure', {})
    observations = []
    for kind, rows in pressure.items():
        if rows is not None:
            some = rows.get('some', {})
            if some.get('avg10') is not None:
                observations.append('{} PSI some avg10={:.2f}%'.format(kind, some['avg10']))
    oom = delta.get('oom_kills')
    if oom is not None:
        observations.append('OOM kills during interval: {}'.format(oom))
    lines.append(u'  Pressure/OOM: {}'.format('; '.join(observations) if observations else 'unavailable'))
    for finding in data.get('findings', []):
        if finding.get('severity') == 'warning':
            lines.append(u'  WARNING: {} — {}'.format(finding['code'], finding['message']))
    return u'\n'.join(lines)


def _parser():
    p = argparse.ArgumentParser(prog='cgroupspy', description='Read-only cgroup VM diagnostics')
    p.add_argument('--root', help='namespace-visible cgroup root')
    p.add_argument('--cgroup-version', '--version', dest='version', type=int, choices=(1, 2))
    p.add_argument('--json', action='store_true', help='emit JSON')
    p.add_argument('--vm', help='guest name, UUID, or exact raw cgroup path')
    p.add_argument('--interval', type=float, help='sampling interval, 0 < seconds <= 60')
    p.add_argument('--repeat', type=float, help='refresh top every N seconds (finite, <= 60)')
    p.add_argument('--libvirt', action='store_true', help='opt in to read-only libvirt UUID lookup')
    sub = p.add_subparsers(dest='command')
    for name in ('list', 'top', 'inspect', 'diagnose', 'pressure', 'topology', 'doctor', 'contention'):
        child = sub.add_parser(name)
        child.add_argument('--root', help='namespace-visible cgroup root', default=argparse.SUPPRESS)
        child.add_argument('--cgroup-version', '--version', dest='version', type=int, choices=(1, 2), default=argparse.SUPPRESS)
        child.add_argument('--json', action='store_true', default=argparse.SUPPRESS, help='emit JSON')
        child.add_argument('--vm', help='guest name, UUID, or exact raw cgroup path', default=argparse.SUPPRESS)
        child.add_argument('--interval', type=float, help='sampling interval, 0 < seconds <= 60', default=argparse.SUPPRESS)
        child.add_argument('--samples', type=int, help='snapshots (2-10; yields samples-1 contention windows) for sustained diagnostics; default is two snapshots/one window', default=argparse.SUPPRESS)
        child.add_argument('--repeat', type=float, help='refresh top every N seconds (finite, <= 60)', default=argparse.SUPPRESS)
        child.add_argument('--libvirt', action='store_true', default=argparse.SUPPRESS, help='opt in to read-only libvirt UUID lookup')
    return p


def _inventory(args):
    return vm_api.VMTree.discover(root_path=args.root, version=args.version,
                                  libvirt_lookup=bool(getattr(args, 'libvirt', False)))


def _top(args, inv, out, err):
    """Use one sampling window per round and never disguise a failed scrape."""
    interval = _interval(args.interval)
    while True:
        start = metrics._clock()
        targets = [_resolve(inv, args.vm)] if args.vm else list(inv.vms)
        first = []
        for guest in targets:
            try:
                first.append((guest, metrics.snapshot(guest)))
            except (IOError, OSError, RuntimeError, ValueError):
                continue
        if first:
            time.sleep(interval)
        rows = []
        for guest, before in first:
            try:
                delta = metrics.snapshot(guest).delta(before)
            except (IOError, OSError, RuntimeError, ValueError):
                continue
            if delta.get('generation_stable'):
                rows.append((guest, delta))
        skipped = len(targets) - len(rows)
        if skipped and not rows:
            raise RuntimeError('Sampling failed for all {} requested guest(s)'.format(skipped))
        if skipped:
            err.write(u'cgroupspy: skipped {} of {} guests: unavailable or replaced\n'.format(
                skipped, len(targets)))
        if args.json:
            values = [{'name': g.name, 'raw_path': g.raw_path, 'delta': d} for g, d in rows]
            out.write(json.dumps(values, ensure_ascii=True, sort_keys=True, allow_nan=False) + '\n')
        else:
            for guest, delta in rows:
                cpu = delta.get('cpu_cores')
                throttle = delta.get('throttled_periods_pct')
                memory = delta.get('memory_current_bytes')
                out.write('{} [{}] CPU={} throttle={} memory={}\n'.format(
                    _display(guest.name), _display(guest.raw_path),
                    'unavailable' if cpu is None else '{:.3f} cores'.format(cpu),
                    'unavailable' if throttle is None else '{:.1f}%'.format(throttle),
                    'unavailable' if memory is None else format_bytes(memory)))
        out.flush()
        if args.repeat is None:
            return
        # Refresh time is part of the requested start-to-start cadence. If a
        # round overruns, start the next one immediately rather than building lag.
        try:
            inv.refresh()
        except (IOError, OSError, RuntimeError, ValueError) as exc:
            raise RuntimeError('Inventory refresh failed: {}'.format(exc))
        remaining = args.repeat - (metrics._clock() - start)
        if remaining > 0:
            time.sleep(remaining)


def _run(args, out, err):
    if args.command == 'topology':
        return Topology.discover().to_dict()
    if args.command == 'doctor':
        result = {'python': sys.version.split()[0], 'cgroup_root': args.root,
                  'requested_version': args.version, 'libvirt': 'read-only lookup requested' if args.libvirt else 'opt-in; not queried', 'checks': []}
        try:
            with _inventory(args) as inv:
                result.update({'cgroup_version': inv.version, 'vm_count': len(inv.vms),
                               'vms': [dict(name=v.name, uuid=v.uuid, raw_path=v.raw_path) for v in inv.vms]})
                result['checks'].append({'name': 'cgroup_inventory', 'status': 'available'})
        except (IOError, OSError, ValueError) as exc:
            result['checks'].append({'name': 'cgroup_inventory', 'status': 'unavailable', 'message': str(exc)})
        return result
    with _inventory(args) as inv:
        if args.command == 'list':
            return [dict(name=v.name, uuid=v.uuid, raw_path=v.raw_path, version=v.version) for v in inv.vms]
        if args.command == 'contention':
            return analyse_contention(inv.vms, args.interval, getattr(args, 'samples', 1))
        if args.command == 'top':
            return _top(args, inv, out, err)
        selected = _resolve(inv, args.vm)
        if args.command == 'inspect':
            return metrics.snapshot(selected).to_dict()
        if args.command == 'diagnose':
            report = diagnose(selected, args.interval)
            return report.to_dict() if args.json else report
        if args.command == 'pressure':
            return metrics.snapshot(selected, fields=('pressure',)).to_dict().get('pressure', {})
    raise ValueError('Unknown command')


def main(argv=None, stdout=None, stderr=None):
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    parser = _parser()
    try:
        args = parser.parse_args(argv)
        if args.command is None:
            parser.print_help(out)
            return 0
        if args.interval is not None:
            _interval(args.interval)
        if hasattr(args, 'samples') and args.command != 'contention':
            raise ValueError('--samples is only valid with contention')
        if args.repeat is not None:
            _interval(args.repeat)
            if args.command != 'top':
                raise ValueError('--repeat is only valid with top')
        if args.command not in ('list', 'doctor', 'topology', 'contention', 'top') and not args.vm:
            raise ValueError('--vm is required for this command')
        value = _run(args, out, err)
        if value is not None:
            if args.json:
                out.write(_json(value) + '\n')
            elif args.command == 'list':
                for vm in value:
                    out.write('{}\t{}\t{}\n'.format(_display(vm['name']), _display(vm['uuid']), _display(vm['raw_path'])))
            elif args.command == 'diagnose':
                text = _human_report(value) + '\n'
                out.write(text.encode('utf-8') if sys.version_info[0] == 2 and out is sys.stdout else text)
            else:
                out.write(_json(value) + '\n')
        return 0
    except (IOError, OSError, RuntimeError, ValueError) as exc:
        message = str(exc).replace('\n', ' ')
        if isinstance(message, bytes):
            message = message.decode('utf-8', 'replace')
        err.write(u'cgroupspy: {}\n'.format(message))
        return 2

if __name__ == '__main__':
    sys.exit(main())
