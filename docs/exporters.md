# Optional monitoring exporters

`cgroupspy.exporters` is an additive, read-only integration in this development source tree. It is not part of the published PyPI 0.3.1 baseline. The core package has no exporter dependency and imports Prometheus and OpenTelemetry lazily. See [release availability](index.md#published-package-versus-this-source-tree).

## Prometheus

Install the optional modern dependency using the `prometheus` extra, or install the listed dependency directly:

```text
prometheus-client>=0.20,<1
```

```python
from cgroupspy.exporters import PrometheusCollector
from prometheus_client import CollectorRegistry, start_http_server

registry = CollectorRegistry()
registry.register(PrometheusCollector(lambda: inventory.vms))
start_http_server(9469, addr="127.0.0.1", registry=registry)
```

The collector calls the VM source on every scrape, so discovery and VM churn are
reflected without restarting the process. Discovery made by the standalone
source is kept open until every VM in that scrape has been sampled, then closed;
caller-owned inventories are never closed by the exporter. A VM is identified by
a 32-character SHA-256 prefix of its raw cgroup path; guest names and paths are
never labels.
Device labels use the kernel device identifier and are bounded to devices
reported by each snapshot. Sampling errors are isolated and represented by
`cgroupspy_collection_errors` rather than exposing exception text.

The standalone command is:

```text
python -m cgroupspy.exporters --help
python -m cgroupspy.exporters --root /sys/fs/cgroup --once
python -m cgroupspy.exporters --root /sys/fs/cgroup --port 9469
```

`--once` emits standard Prometheus text. The listener validates ports in
`1..65535` and accepts only `127.0.0.1`, `localhost`, or `::1`; it never binds a
non-loopback address by default.

Exported values include CPU usage/throttling counters, memory current and
limit gauges, OOM counters, per-device I/O byte/operation counters, and PSI
stall counters (seconds). Counters are raw cgroup totals and are not added to
an accumulator on repeated collections, so Prometheus handles resets and
rates. Missing kernel files remain absent rather than being represented as
zero.

## OpenTelemetry

Install the optional modern dependencies using the `opentelemetry` extra, or install the listed dependencies directly:

```text
opentelemetry-api>=1.20,<2
opentelemetry-sdk>=1.20,<2  # test/dev verification only
```

A caller supplies the meter and VM source:

```python
from cgroupspy.exporters import OpenTelemetryExporter
OpenTelemetryExporter(meter, lambda: inventory.vms).register()
```

Observable gauges and counters invoke the source at collection time. The
exporter uses only the caller-injected meter; it does not configure an SDK or
send data externally. Attributes are limited to a hashed `instance` and, for
I/O, the device identifier.

Unavailable fields are omitted, not converted to zero. Cgroup replacement,
permission failures, malformed files, and VM disappearance result in a skipped
sample and do not stop other VMs from being collected. OpenTelemetry registers
one instrument per metric family (including one pressure family labelled by
resource); all callbacks share a short 100ms scrape cache, avoiding repeated
full-inventory rescans during one SDK collection while allowing later scrapes to
refresh. Terminal discovery errors are not reported as successful one-shot
collections.

Prometheus reserves the target label `instance`. Because the exporter emits its
own `instance` identity label, Prometheus may rename the scraped label to
`exported_instance` when an external target `instance` is present. Dashboards
should query `exported_instance` in that deployment (or explicitly relabel it
back to `instance`); the exporter label contract itself remains `instance`.

One-shot text exposition works without installing an HTTP server or telemetry
SDK. The optional Prometheus client is required for a registry or listener. A
collector does not close a caller's `VMTree`; it closes only its own discoveries.
The path-derived identifier is pseudonymous, not a secret or access boundary.

## Dashboard quick-start

The package data file `share/cgroupspy/dashboards/cgroupspy.json` is an
importable Grafana dashboard definition; it is not automatically installed in
Grafana. Import it through Grafana's dashboard UI or provisioning workflow,
then configure a Prometheus data source that scrapes the loopback exporter via
an appropriate local collector/proxy. If Prometheus has a target `instance`
label, use `exported_instance` for cgroupspy series as noted above. Dashboard
availability is not evidence of a deployed monitoring service.
