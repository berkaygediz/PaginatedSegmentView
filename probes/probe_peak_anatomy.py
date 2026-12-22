# probe_peak_anatomy.py - BUILD-PEAK ANATOMY at proxy scale (1.2M):

import gc
import sys
import time

import psutil
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

SIZE = 1_200_000


def _rss():
    return psutil.Process().memory_info().rss / (1024 * 1024)


def _settled(store):
    return all(
        not getattr(s, "_scan_dirty", False) and getattr(s, "_scan_state", None) is None
        for s in store.segments
    )


def main():
    app = QApplication(sys.argv)

    a0 = _rss()
    html = "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(SIZE)
    )
    a1 = _rss()
    input_mb = a1 - a0
    print(f"A0 app baseline:        {a0:8,.0f} MB", flush=True)
    print(
        f"A1 +input string:       {a1:8,.0f} MB  (delta {input_mb:,.0f} MB"
        f" · getsizeof {sys.getsizeof(html) / (1024 * 1024):,.0f} MB)",
        flush=True,
    )

    samples = []

    def _on_prog(done, total):
        # backlog counter: non-keep segments sitting WARM while their
        warm = sum(
            1
            for i, s in enumerate(store.segments)
            if i not in store._early_keep and not store.is_cold(s)
        )
        samples.append((done, _rss(), warm))

    t0 = time.perf_counter()
    store = SegmentStore(html, wait=False, early_cool=True)
    head_s = time.perf_counter() - t0
    a2 = _rss()
    print(
        f"A2 +head (source+seg0): {a2:8,.0f} MB  (delta {a2 - a1:,.0f} MB"
        f" · head {head_s:,.1f} s)",
        flush=True,
    )

    # High-water check: the constructor has consumed the string; drop
    # our reference and see whether the OS ever sees those pages again.
    del html
    gc.collect()
    app.processEvents()
    a3 = _rss()
    returned = a2 - a3
    print(
        f"A3 after del html+gc:   {a3:8,.0f} MB  (returned {returned:,.0f} MB"
        f" of ~{input_mb:,.0f} -> {'YES' if returned > input_mb * 0.5 else 'NO (allocator high-water)'}",
        flush=True,
    )

    done = {"d": False}
    store.buildFinished.connect(lambda: done.__setitem__("d", True))
    store.buildProgress.connect(_on_prog)
    deadline = time.perf_counter() + 900.0
    while time.perf_counter() < deadline:
        app.processEvents()
        if done["d"] and _settled(store):
            break
        time.sleep(0.02)
    a4 = _rss()
    max_warm = max((w for _d, _r, w in samples), default=0)
    print(
        f"   warm-backlog max:    {max_warm:8d} segment"
        f" (~{max_warm * 100:,.0f} MB transient, est.)",
        flush=True,
    )
    n = len(store.segments)
    print(f"A4 build end:           {a4:8,.0f} MB  ({n} segments)", flush=True)

    win = SegmentedWindow(store, cold_window=True)
    win.resize(1100, 850)
    win.show()
    app.processEvents()
    total = store.total_pages()
    for frac in (0.5, 0.999, 0.1):
        win.scroll_to_page(max(0, min(int(frac * (total - 1)), total - 1)))
        t = time.perf_counter() + 4.0
        while time.perf_counter() < t:
            app.processEvents()
            time.sleep(0.02)
    a5 = _rss()
    print(f"A5 after navigation:    {a5:8,.0f} MB", flush=True)

    peak = max(a1, a2, a4)
    peak_at = "HEAD moment (A2)" if a2 >= a4 else "BUILD END (A4)"
    print("--- anatomy verdict ---------------------------------------", flush=True)
    print(f"peak {peak:,.0f} MB at {peak_at}", flush=True)
    print(
        f"input share of peak: ~{input_mb:,.0f} MB"
        f" ({100 * input_mb / peak:,.0f}%)"
        + (
            " -- droppable post-head (cuts the peak)"
            if peak_at.startswith("BUILD")
            else " -- NOT droppable at head moment (only streaming head cuts it)"
        ),
        flush=True,
    )
    print(
        f"high-water: del returned {returned:,.0f}/{input_mb:,.0f} MB"
        " -> peak persistence is "
        + ("REFUTED" if returned > input_mb * 0.5 else "REAL (never allocate it)"),
        flush=True,
    )
    print("PEAK-ANATOMY PROBE OK", flush=True)
    sys.exit(0)


if __name__ == "__main__":
    main()
