# probe_segment_ram.py - W-RAM measurement probe: where the memory

import argparse
import gc
import sys
import time

import psutil
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentStore


def _rss_mb():
    return psutil.Process().memory_info().rss / (1024 * 1024)


def _settled(store):
    return all(
        not getattr(s, "_scan_dirty", False) and getattr(s, "_scan_state", None) is None
        for s in store.segments
    )


def _pump(app, seconds):
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        app.processEvents()
        time.sleep(0.01)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--blocks", type=int, default=100_000)
    args = ap.parse_args()

    app = QApplication(sys.argv)

    # Baseline
    p0 = _rss_mb()
    print(f"Baseline:               {p0:8,.0f} MB", flush=True)

    # Build (classic sync path: the build anatomy's original subject)
    t0 = time.perf_counter()
    store = SegmentStore(
        "".join(
            f"<p>filler paragraph {i} with plain running text</p>"
            for i in range(args.blocks)
        )
    )
    build_s = time.perf_counter() - t0
    p1 = _rss_mb()
    print(
        f"Build ({build_s:,.1f} s):   {p1:8,.0f} MB"
        f"  ({len(store.segments)} segments,"
        f" {(p1 - p0) / max(1, len(store.segments)):,.1f} MB/seg)",
        flush=True,
    )

    # Settle (layout)
    deadline = time.perf_counter() + 300.0
    while time.perf_counter() < deadline:
        app.processEvents()
        if _settled(store):
            break
        time.sleep(0.01)
    p2 = _rss_mb()
    print(
        f"Settle (+layout):    {p2:8,.0f} MB"
        f"  (layout share {p2 - p1:,.0f} MB ="
        f" {100.0 * (p2 - p1) / max(1.0, p2 - p0):.1f}%)",
        flush=True,
    )

    # Trim: clearLayout on every block
    pages_before = store.total_pages()
    for seg in store.segments:
        doc = seg.document()
        block = doc.begin()
        while block.isValid():
            block.layout().clearLayout()
            block = block.next()
    gc.collect()
    _pump(app, 1.0)
    p3 = _rss_mb()
    print(
        f"Trim (clearLayout): {p3:8,.0f} MB"
        f"  (pages {pages_before}->{store.total_pages()}, unchanged;"
        f" RSS delta {p3 - p2:+,.0f} MB -- lower bound only)",
        flush=True,
    )

    # Cold: the original probe used manual serialize+destroy;
    released = 0.0
    for seg in store.segments:
        before = _rss_mb()
        if store.cool(seg):
            gc.collect()
            released += max(0.0, before - _rss_mb())
    p4 = _rss_mb()
    print(
        f"Cold (store.cool):   {p4:8,.0f} MB"
        f"  (released ~{released:,.0f} MB; all-cold floor)",
        flush=True,
    )

    # Warm-up: rebuild ONE segment from its cache
    t0 = time.perf_counter()
    seg0 = store.segments[0]
    store.warm(seg0)
    warm_ms = (time.perf_counter() - t0) * 1000.0
    p5 = _rss_mb()
    print(
        f"warm seg0:           {p5:8,.0f} MB"
        f"  ({warm_ms:,.0f} ms; blocks {seg0.document().blockCount():,}",
        flush=True,
    )
    print("SEGMENT-RAM PROBE OK", flush=True)
    sys.exit(0)


if __name__ == "__main__":
    main()
