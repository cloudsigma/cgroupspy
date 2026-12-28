# Synthetic VM scale benchmark

`benchmarks/vm_scale.py` measures the read-only v2 inventory and snapshot paths
against generated, ordinary-file fixtures. It creates escaped/nested libvirt
scope layouts with 4 vCPUs, one I/O thread, and an emulator per guest. It
reports discovery, full snapshot, repeat-snapshot-plus-delta, refresh, peak
process RSS, and net open-file-descriptor change. Each case uses a fresh
`TemporaryDirectory`, automatically removed on success or failure.

Run from the repository root with Python 3.9 or newer:

```sh
PYTHONPATH=. python3 -B benchmarks/vm_scale.py --sizes 5 10 --json
# Full requested scale set:
PYTHONPATH=. python3 -B benchmarks/vm_scale.py --json
```

The defaults are 100, 500, and 1,000 guests. `--sizes` accepts positive guest
counts. `--json` emits a structured result suitable for archiving/comparison;
otherwise the script prints a concise row per size. The benchmark validates
discovered guest and thread counts, snapshot CPU/memory values, refreshed
inventory size, stable generation, positive deterministic CPU and I/O deltas,
and zero net descriptor change where `/proc/self/fd` is available. It
intentionally changes known fixture counters between rounds before measuring
the repeated sample and delta calculation.

## Repeatability and resource use

Use the same Python version, checkout/revision, host, filesystem, and otherwise
quiet conditions when comparing runs. Run multiple times and compare the
reported individual phases rather than treating one result as a guarantee.
Peak RSS is the process high-water mark and includes interpreter and all runs
already completed in that process; it is not a per-case memory measurement.
Temporary disk use is proportional to guest count and nested directories/files;
run only where the temporary filesystem has room, and use `--sizes` for a
smaller check. No fixture, dependency, or result file is retained by default.

## Interpretation limits

These are synthetic filesystem operations, not kernel cgroup reads, actual
libvirt/QEMU workloads, host contention, or production throughput. Results
cannot establish real guest performance, service capacity, scalability targets,
latency guarantees, or suitability for a particular deployment. Filesystem,
cache, interpreter, and machine differences can dominate. There are no pass/fail
speed thresholds: correctness assertions are gates, timings are observations.
Real kernel and guest lifecycle acceptance requires separate isolated evidence.
