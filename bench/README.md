# Segmentillion benchmarks

This directory contains reproducible measurement, comparison, and compression
tools for the paginated engines (`PaginatedDocumentView` and
`PaginatedSegmentView`). The scripts are intended for local evaluation and
regression analysis; their outputs are written under the git-ignored
`bench/baselines/` directory by default.

Reference figures reported in the package READMEs were produced with these
tools. Absolute timings and memory use depend on hardware, operating system,
Python/Qt versions, power management, and background load; run the tools on
your own system before citing local figures.

## Requirements

- Python 3.14+ environment with the project and local packages installed from
  the repository root:

  ```bash
  pip install -r requirements.txt
  pip install --no-deps -e .
  ```

- Run all commands from the repository root.
- Keep the machine idle while measuring, and avoid interacting with the system
  during a run.
- `codec_anomaly_check.py` additionally requires `brotli` alongside
  `zstandard`.
- On headless Linux, set `QT_QPA_PLATFORM=offscreen` and install the Qt
  platform libraries required by PySide6.

## Tools

| Script | Purpose |
| --- | --- |
| `library_bench.py` | Statistical benchmark for `PaginatedSegmentView`: one fresh process per scenario/size/run, medians and spreads, freeze watchdog, and deterministic identity gates. |
| `limits_bench.py` | Memory/scale ceiling ladder using fresh processes, peak-RSS sampling, a configurable memory cap, projections, and clean stops. Use `--stream` for the streaming build path. |
| `compare_engines.py` | Compares `PaginatedDocumentView` and `PaginatedSegmentView` with deterministic integrity checks; supports `--quick` and `--compare` against a saved baseline text file. |
| `compression_survey.py` | Compares compression codecs and layouts for segment HTML. Accepts a corpus directory; the default is `bench/compression_corpus/`. |
| `codec_anomaly_check.py` | Micro-check of compression-level ordering for zstd and brotli on a single corpus segment. |

## Typical commands

```bash
# Full segmented-view benchmark (N=5, reference sizes)
python bench/library_bench.py --sizes 100000,300000 --runs 5

# Quick smoke run
python bench/library_bench.py --scenarios typing --runs 1

# Scale ceiling ladder (streaming path)
python bench/limits_bench.py --stream --sizes 300000

# Engine comparison
python bench/compare_engines.py --quick
python bench/compare_engines.py

# Compression survey on a real text corpus
python bench/compression_survey.py path/to/corpus

# Codec level-order micro-check (requires brotli)
python bench/codec_anomaly_check.py
```

Each script prints its command-line options and writes timestamped reports and
JSON results under `bench/baselines/` (or the directory selected by the script).
Inspect `--help` for the full option set before running long ladders.

## Measurement policy

- Run on an idle machine with stable power/thermal conditions. Laptops should
  be connected to power and not throttling.
- Use a fresh Python process per scenario and multiple repetitions. Reject
  results with noisy spreads and repeat the measurement.
- Only publish numbers that pass the deterministic identity and integrity
  gates: byte-identical round-trips, content hashes, page-count invariants, and
  edit/undo integrity. A failed gate exits non-zero and invalidates the run.
- Structural results (format headers, page-break invariants, round-trip
  identity) are deterministic; timings and peak memory are environment-specific.
- Record the Python, PySide6, zstandard, and operating-system versions alongside
  any published timing or memory figure.
- `bench/baselines/` and `bench/compression_corpus*/` are local scratch/output
  locations and are not committed to version control.

## Related probes

Focused regression probes for the paginated engines live under
`packages/paginated-document-view/tests/` and
`packages/paginated-segment-view/probes/`. The package test runners
(`tests/run_all.py` in each package) provide the fast, deterministic baseline
used by the test suite; the probes and benchmarks here provide broader
diagnostics and scale measurements.
