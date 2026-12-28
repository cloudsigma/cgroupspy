# Installation

The core `cgroupspy` package has no mandatory runtime dependencies and supports
Python 2.7 and Python 3.6 or newer (excluding Python 3.0–3.5).
That metadata boundary describes the historical core package contract, not
every additive CLI/integration tool. The searchable documentation build is
separate and requires Python 3.8 or newer, as specified by
`requirements/docs.txt`.

The published PyPI release `0.3.1` predates the CLI and exporter entry points
described here. To use these unreleased additions from a source checkout, run
from its root:

```sh
python -m pip install .
```

This installs the `cgroupspy` and `cgroupspy-exporter` command-line entry
points from the checkout. Core inventory and exporter observation are
read-only; explicit PSI trigger registration and policy apply are separate,
opt-in operations described in [events](events.md) and [policies](policies.md).
The optional
libvirt integration is never enabled automatically. The core package has no
mandatory runtime dependencies.

## Optional integrations

Install only the integrations you need:

```sh
python -m pip install '.[prometheus]'
python -m pip install '.[opentelemetry]'
python -m pip install '.[exporters]'
```

`prometheus` adds `prometheus-client>=0.20,<1`; `opentelemetry` adds
`opentelemetry-api>=1.20,<2`; `exporters` adds both. Importing the core package
does not require either dependency.

The `libvirt` extra is opt-in and requires Python 3.9 or newer; it selects
`libvirt-python>=12.10,<13`. This is a source distribution, so building it
requires the host's libvirt development headers/libraries and Python build
tooling. On supported system images, prefer the distribution-packaged Python
libvirt binding, especially for older interpreters, and omit this extra. The
`libvirt` extra does not install or enable libvirt services; lookup remains
explicitly opt-in and read-only. cgroupspy does not change guest state.

The Grafana dashboard is shipped as a shared data file at
`share/cgroupspy/dashboards/cgroupspy.json` in the installation data prefix.
