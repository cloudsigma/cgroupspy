# Read-only diagnostics and CLI

`cgroupspy.diagnostics.diagnose(vm, interval=None)` samples once, waits a bounded interval (default 0.25 seconds; accepted range is greater than zero through 60 seconds), then samples again. It returns a report with `summary()` and JSON-safe `to_dict()`. Findings include explicit evidence and conservative interpretations; they do not establish causation. Missing, denied, malformed, reset, or replaced counters remain unavailable rather than becoming zero/rates. See [metrics](metrics.md) for the snapshot and delta schema and units.

`analyse_contention(vms, interval=0.25)` takes one first round, one shared wait, and one second round for the inventory. It reports same-window CPU and per-device I/O overlap and includes topology placement checks where available. Overlap, throttling, or placement are observations, not proof of interference or noisy-neighbour causation. Empty inventories are valid. All collection is read-only.

For bounded sustained evidence, pass `samples=2..10` (or `contention --samples 4`). This collects that many snapshots, yielding `samples - 1` shared windows separated by `interval` seconds; the default remains the original two snapshots/one window. Every qualifying window must independently have CPU PSI `some` stall time of at least 10% of elapsed wall time and CPU consumption at least 90% of a stable known quota entitlement; where quota is unavailable, a non-empty effective/requested CPU pin mask supplies only a bounded placement-capacity estimate. PSI deltas are microseconds per window; `cpu_cores` are average cores consumed. Missing/disabled PSI, unknown capacity, resets, replacement, entitlement drift, skipped windows, or invalid counters yield unknown/not-established evidence, never zeros. Pressure in one window and demand in another do not combine. CPU usage or throttling alone does not trigger this finding. Even a positive result does not prove host-wide saturation or identify another guest as cause.

The opt-in result adds `sustained` per-guest evidence and `numa` rows where native `memory.numa_stat` and topology/masks are available. Kernel `memory.numa_stat` amounts are bytes. The report uses one disjoint kernel category (`anon`, else `file`, else `kernel`) to avoid summing overlapping totals. It compares non-zero observed amounts to measured CPU-local and allowed node sets. A remote placement finding requires bytes outside a known allowed-node mask or outside a known CPU-local set; zero-valued nodes and unknown CPU locality do not count as remote evidence. Missing masks, topology, or native data suppress strong conclusions. `measured_remote_placement` describes placement only, not imbalance severity or performance impact. Default contention calls do not read NUMA data; opt-in collection is read-only and bounded by ten snapshots.

The sustained result separately reports `sustained_cpu_starvation_risk`: repeated CPU PSI `full` stall deltas of at least 10% of elapsed time, below a stable known quota/pin capacity, with measured positive parent CPU periods and zero parent throttled periods. If vCPU child indices are present, every index must remain unchanged and each qualifying window must have valid, non-reset positive period deltas and throttled-period deltas in range for every child, all measured as zero throttles. Missing baselines/counters, zero or absent period denominators, reset/replacement, changed/added/removed indices, or invalid child rate bounds make starvation evidence unknown. This does not suppress independent positive child throttling percentages or findings. An empty child inventory retains the prior parent-only semantics; unknown is never treated as measured zero. This is only a signal; it does not attribute stalls to another VM. NUMA rows include largest observed node bytes/share and, only when CPU-local topology is fully mapped, all reported nodes are known, and the category total is nonzero, remote bytes/fraction relative to that CPU-local set. Shares are descriptive placement distributions, not causal or performance claims.

## CLI

Use `python -m cgroupspy` or `python -m cgroupspy.cli`; the source checkout defines `cgroupspy` and `cgroupspy-exporter` console scripts. Commands: `list`, `top`, `inspect`, `diagnose`, `pressure`, `topology`, `doctor`, and `contention`. Common options are `--root`, `--cgroup-version 1|2` (`--version` alias), `--vm NAME|UUID|RAW_PATH`, `--interval SECONDS`, and `--json`. Ambiguous names fail rather than choosing discovery order; UUID and exact raw path can disambiguate. `top` is noninteractive and finite by default; `--repeat SECONDS` explicitly enables repeated output, with a bounded interval. Read-only collection is default; `--libvirt` explicitly enables read-only UUID lookup for supported commands. CLI commands do not apply resource policy or write cgroup controls. `doctor` checks visible inventory without requiring a guest or libvirt.

Examples:

```sh
python -m cgroupspy --root /sys/fs/cgroup --cgroup-version 2 list --json
python -m cgroupspy --root /sys/fs/cgroup --vm guest diagnose --interval 1 --json
python -m cgroupspy --vm guest top --interval 1
python -m cgroupspy --root /sys/fs/cgroup doctor --json
python -m cgroupspy --root /sys/fs/cgroup contention --interval 1 --json
```

CLI errors go to stderr with exit status 2. Names are JSON-escaped in JSON mode. `topology` reads sysfs from its default host path; the library API `Topology.discover(sys_root=...)` supports isolated fixtures. Package metadata may continue to declare the historical Python 2.7 / 3.6+ runtime contract while newer CLI and docs tooling has narrower practical requirements; see [compatibility](compatibility.md) and [testing](testing.md).

## CLI output notes

`cgroupspy top` samples every discovered VM in one shared interval; `--vm`
restricts the table to a guest name, UUID, or exact cgroup path. It is a
finite one-shot by default. `--repeat SECONDS` refreshes the inventory and
targets a start-to-start cadence including sampling and refresh time. A slow
round delays the next one; the tool never runs overlapping rounds. When only
some guests disappear or fail, `top` writes a skipped count to stderr and keeps
valid rows. If every requested sample fails or a refresh fails, it exits with
status 2. A genuinely empty inventory is successful. JSON output is one array
of per-VM deltas per round, one line at a time.

`cgroupspy diagnose --vm ID` prints a compact human report by default. Use
`--json` for the structured report. Unavailable readings are labelled as such;
an unlimited memory maximum is shown distinctly from missing data. Warnings
are derived only from findings in the paired snapshots. `contention` compares
measured CPU and per-device I/O in a shared window and includes placement
checks; overlap and throttling are observations, not proof of causality.
`--libvirt` explicitly opts into read-only UUID lookup; it is never enabled by
default.
