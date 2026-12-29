# Installation

The core `cgroupspy` package has no mandatory runtime dependencies and supports
Python 2.7 and Python 3.6 or newer (excluding Python 3.0–3.5).
That metadata boundary describes the historical core package contract, not
every additive CLI/integration tool. The searchable documentation build is
separate and requires Python 3.8 or newer, as specified by
`requirements/docs.txt`.

Use a fresh virtual environment. Choose one installation method:

* When listed on [PyPI](https://pypi.org/project/cgroupspy/), install the
  exact release with `python -m pip install 'cgroupspy==1.0.0'`.
* For a [GitHub release](https://github.com/cloudsigma/cgroupspy/releases),
  compare the download with the matching entry in that release's `SHA256SUMS`.
  Then use `python -m pip install ./cgroupspy-1.0.0-py2.py3-none-any.whl`
  or `python -m pip install ./cgroupspy-1.0.0.tar.gz`.
* For a checked-out copy of the 1.0.0 source, run `python -m pip install .`
  from the project root.

Verify from outside the source checkout:

```sh
python -m pip check
python -c 'import cgroupspy; print(cgroupspy.__version__)'  # 1.0.0
python -m cgroupspy --help
```

The `cgroupspy` and `cgroupspy-exporter` entry points are installed together.
Inventory and exporter observation are read-only. PSI trigger registration and
policy application are separate, explicit operations described in
[events](events.md) and [policies](policies.md).

## Optional integrations

For a PyPI installation, choose the extra you need:

```sh
python -m pip install 'cgroupspy[prometheus]==1.0.0'
python -m pip install 'cgroupspy[opentelemetry]==1.0.0'
python -m pip install 'cgroupspy[exporters]==1.0.0'
```

For source installs, use the same extra on the local path, for example
`python -m pip install '.[exporters]'` from the project root.

`prometheus` adds `prometheus-client>=0.20,<1`; `opentelemetry` adds
`opentelemetry-api>=1.20,<2`; `exporters` adds both. Importing the core package
does not require either dependency.

The `libvirt` extra is opt-in and requires Python 3.9 or newer; it selects
`libvirt-python>=12.10,<13`. This is a source distribution, so building it
requires the host's libvirt development headers/libraries and Python build
tooling. On supported system images, prefer the distribution-packaged Python
libvirt binding, especially for older interpreters, and omit this extra. The
`libvirt` extra does not install or enable libvirt services; lookup remains
explicitly opt-in and read-only. The separate [manager API](policies.md#libvirt)
requires a caller-supplied writable domain and explicit policy application.

The Grafana dashboard is shipped as a shared data file at
`share/cgroupspy/dashboards/cgroupspy.json` in the installation data prefix.
