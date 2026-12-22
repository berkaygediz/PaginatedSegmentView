# PaginatedSegmentView

Word-like paginated document engine for PySide6, designed for very large
documents. One document is split into segments of approximately 25,000
paragraphs; each segment is a full `QTextBrowser`-based paginated editor
virtualized behind a single continuous page space. The reference scale
verification covers **1,030,880 pages in one document** with save, cold-open,
and round-trip checks.

Status: production-integrated in Segmentillion, with 34 focused regression
probes in `probes/` and deterministic identity checks. Benchmark tooling is in
[`bench/`](bench/README.md) (`library_bench.py`, `limits_bench.py`,
`compare_engines.py`, `compression_survey.py`, `codec_anomaly_check.py`).

## Features

- Segmented content model with table-safe segment boundaries.
- Classic fluid build (`wait=False`, optional early cooling) and streaming
  string-level build (`from_html_streaming`) that avoids a monolithic HTML
  parse and multi-gigabyte source document.
- Warm/cold memory window: visible segments stay warm, completed segments cool
  to serialized HTML plus cached page/block counts; segments with undo history
  are never cooled.
- Continuous page space across segments with a single scroll host and a
  virtualized canvas.
- Cross-segment selection (`Ctrl+A`/`Ctrl+C`), whole-document delete, undo/redo,
  find with correct paging, sliced asynchronous replace-all, and content flow
  across segment boundaries.
- SEGDOC4 container: zstd-3 frames, 16-byte offset index, memory-mapped lazy
  reads on cold open, and verbatim byte-range re-saves for unmodified segments.

## Requirements

- Python **3.14+**
- Runtime dependencies:
  - `paginated-document-view>=1.0.0`
  - `pyside6>=6.11.1`
  - `zstandard>=0.25.0`

## Installation

Once published on PyPI:

```bash
pip install paginated-segment-view
# or
uv add paginated-segment-view
```

From the package directory:

```bash
pip install .
```

Editable development install from the repository root:

```bash
pip install -e packages/paginated-segment-view
```

## Quick start

```python
from paginated_segment_view import (
    SegmentedWindow,
    SegmentStore,
)

# Scale path (recommended): streaming build + early cooling.
# No monolithic parse and no multi-GB source document; the first segment is
# ready in roughly 0.1-1.4 s and completed segments cool immediately.
store, stats = SegmentStore.from_html_streaming(html)
view = SegmentedWindow(store, cold_window=True)

# Classic path (default): fluid build with the same content model.
store = SegmentStore(html, wait=False, early_cool=True)

# Save / open (SEGDOC4: zstd-3 frames + offset index, lazy byte ranges).
store.save("doc.segdoc4")                                  # streamed frames
store = SegmentStore.load("doc.segdoc4", early_cool=True)  # cold open

```

## Segmented model and memory lifecycle

- `SegmentStore` splits content at paragraph boundaries near
  `SEGMENT_BLOCKS` (25,000 blocks). A boundary that would fall inside a table
  moves to the end of that table so tables never straddle segments.
- Warm segments hold live Qt documents. Cooling serializes a segment to HTML
  and retains only its HTML and page/block metadata, releasing the QTextDocument
  layout objects.
- Cold opens (`early_cool=True`) defer decoding: SEGDOC4 entries are lazy
  byte ranges over a read-only memory mapping, decoded only when warmed.
- `total_pages()` uses exact counts for warm/scanned segments and a
  block-count estimate (`max(1, round(blocks / 33))`) for cold segments; the
  estimate converges as segments are visited and warmed.
- Segments that carry undo history are protected from cooling.

## Reference measurements

The tables below are reproducible reference measurements produced with
`bench/library_bench.py` and `bench/limits_bench.py` (medians of N=5 fresh
processes; deterministic identity gates must pass before numbers are
reported). Absolute timings, file sizes, and memory use depend on CPU, RAM,
storage, Python/Qt versions, and system load; re-run the tools for local
figures.

| Metric | 100,000 blocks | 300,000 blocks |
| --- | --- | --- |
| Pages | 3,033 | 9,097 |
| Typing, median | 21.9 ms | 22.1 ms |
| Build settle (fluid) | 9.6 s | 29.1 s |
| Save | 269 ms / 16.4 MB | 808 ms / 49.4 MB |
| RAM while navigating | -38% | -74% |

Streaming build (`from_html_streaming`) reference points:

| | 300K | 1.2M | 17M | 34M |
| --- | --- | --- | --- | --- |
| Pages | 9,096 | 36,384 | 515,440 | 1,030,880 |
| First segment | 0.14 s | 0.16 s | 1.15 s | 1.37 s |
| Peak RAM | 430 MB | 687 MB | 3.4 GB | 6.3 GB |
| Settle | 1.5 s | 1.5 s | 1.5 s | 1.5 s |
| Save | 193 ms | 331 ms | 1.6 s | 3.4 s (1.68 GB/s) |
| Cold open | 1.36 s / 69 MB | 1.79 s / 72 MB | 2.02 s / 152 MB | 2.11 s / 230 MB |

Classic build (fluid + early cooling) at 17M for comparison: head 157.7 s,
settle 1,397 s, peak 7.6 GB. The streaming path removes the monolithic head
parse and the multi-GB source document entirely: 137x faster first content and
-55% peak RAM.

Cold-open cost model (four measured points, 300K to 34M): about 1.3 s fixed
plus 0.3 ms per segment in time, and 67 MB plus 0.12 MB per segment in RAM. A
5.7 GB file opens in 2.1 s at 230 MB. Unmodified segments save as verbatim
byte ranges: save, cold-load, save again is byte-identical by construction and
covered by identity checks.

Typing is size-flat: 21.9 to 22.1 ms across a 3x size change (N=5), and
15.5-16.6 ms single-run medians from 300K to 17M. Cold jumps to a far page are
size-independent (about 3 s for three segment warms and scans; the keep-window
is O(1) in document size).

## Technical limits

The ceiling ladder (`bench/limits_bench.py`) uses a fresh process per step,
20 ms RAM-peak sampling, a configurable 70% memory self-cap, projections that
stop a step before it starts, and a 300K cross-check against recorded numbers.

- **Verified maximum**: 34,000,000 blocks, 1,030,880 pages, 1,360 segments.
  Build, navigate, type, save, and reopen all passed with peak RSS 6.3 GB under
  the 70% benchmark cap.
- **Streaming peak model**: cold-cache strings + input string + keep/base; no
  source document exists. At 34M: 6.3 GB measured.
- **Classic peak model**: about 1.8 GB + 0.4 KB per block; verified at 17M
  (515,441 pages, 7.6 GB).
- **Memory projection (streaming path, 70% cap)**: 68M blocks projects to about
  12.5 GB, above the 9.8 GB cap, so the next doubling exceeds the benchmark
  budget; 34M is the highest verified step.
- **Unreachable before RAM (Qt architecture)**: int32 scrollbar range (about
  2M pages at these geometries) and scene height `qreal`.

## Format: SEGDOC4

SEGDOC4 is the current save format. It has a 20-byte little-endian header
(`<8sIQ`: 8-byte magic `SEGDOC4\0`, uint32 segment count, uint64 index offset
starting at byte 12), followed by one zstd-3 frame per segment's HTML payload
written back-to-back with no separators, then a 16-byte-per-segment index
(`<QII`: frame offset uint64, frame length uint32, block count uint32). Saving
writes a temporary file and atomically replaces the target. Loading
memory-maps the file; cold entries are lazy byte ranges decoded only when a
segment warms.

Compression measured with `bench/compression_survey.py` on a natural-language
corpus: **3.11x ratio** and about **900 MB/s decompression** (a 4 MB segment
costs about 4.5 ms to warm, negligible against the 300-550 ms document build).
The survey projects 17M blocks to about 909 MB on disk versus 2,827 MB
uncompressed. Unmodified cold segments save as verbatim byte ranges; save,
cold-load, save again is byte-identical by construction.

The full binary layout is specified in [`docs/FORMAT.md`](docs/FORMAT.md).

## Known limits

- The streaming build runs as one sequential synchronous block (214 s at
  34M). First content is immediate, and the remaining work completes in
  that block.
- Large find operations use asynchronous search with cold-segment
  prefiltering; a no-hit search over cold segments still visits every
  segment. Replace-all runs asynchronously in per-segment slices.
- Whole-document undo/redo and dense replace also warm all segments and are not
  scale-ready beyond about 2M blocks.
- `total_pages()` after a cold open or streaming build is an estimate until
  segments are visited.
- A mid-document edit drops the whole-document undo group (Word section
  semantics).

## Verification and benchmarks

- `bench/library_bench.py`: 11 scenarios x N fresh processes; medians, spreads,
  a 20 ms freeze watchdog, and identity gates (byte-identical round-trips,
  content hash, undo integrity). A failed gate exits non-zero and blocks
  publication of numbers.
- `bench/limits_bench.py`: ceiling ladder (`--stream` for streaming), clean
  projection stops, and availability checks.
- 33 probes in `probes/`: classic-path checks (segments, typing, scroll, cold
  window, RAM anatomy) and streaming-path checks (early-cool steady state, cold
  open, streaming identity, peak anatomy, find paging, and cool refusal).
- All benchmark runners write timestamped reports and JSON results under
  `bench/baselines/` (git-ignored).

Benchmarks are machine-dependent. The figures above are reference
measurements; re-run the tools on your system and record your own environment
when publishing results.

## Examples

A self-contained example is included in `examples/basic.py`. Run it from the
package directory:

```bash
python examples/basic.py
```

The example builds a segmented store, saves it as a SEGDOC4 file, loads it, wraps it in a `SegmentedWindow`, and prints segment and page information.

## Building and releasing with uv

The package is self-contained and can be moved to its own repository without
changes. Build distributions with uv from the package directory:

```bash
uv build
```

This writes the 1.0.0 wheel and source distribution (`dist/*.whl` and
`dist/*.tar.gz`). The source distribution includes `src/`, `tests/`,
`examples/`, `README.md`, `LICENSE`, `SECURITY.md`, and `pyproject.toml`.

Upload to PyPI manually when a release is ready. Use an account-scoped API
token for a package's first upload and a project-scoped token afterwards:

```bash
UV_PUBLISH_TOKEN=... uv publish --trusted-publishing never
```

A tag matching `v*`, or a manual workflow run with a tag, triggers the
included `.github/workflows/release.yml`. The workflow tests the package on
Ubuntu and Windows, runs Ruff, runs the tests and example, builds the
distributions, and attaches the wheel and source distribution to the GitHub
release. It does not upload to PyPI.

This package depends on `paginated-document-view>=1.0.0`. Publish
`paginated-document-view` 1.0.0 to PyPI before publishing
`paginated-segment-view`.

## Security

Report security issues privately as described in [SECURITY.md](SECURITY.md).

## Tests

From the package directory:

```bash
python tests/run_all.py
```

The suite passes **14/14 checks**: version metadata, exports, classic
build, page computation, SEGDOC4 header/layout, warm load count and pages,
content round-trip, lazy cold open, cold page estimate, invalid magic and
truncated header rejection, and streaming build.

## License

Apache License 2.0. See [LICENSE](LICENSE).
