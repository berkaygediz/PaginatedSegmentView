# probe_cold_300k.py - main gate: the 300k document LIVES at a

import gc
import sys
import time

import psutil
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 300_000
RSS_GATE_MB = 600.0


def rss_mb():
    gc.collect()
    time.sleep(0.05)
    return psutil.Process().memory_info().rss / (1024 * 1024)


def settle(segs, timeout=300.0):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        QApplication.processEvents()
        if all(
            not getattr(s, "_scan_dirty", False)
            and getattr(s, "_scan_state", None) is None
            for s in segs
        ):
            return True
        time.sleep(0.02)
    return False


def wait_rebalance(window, timeout=120.0):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        QApplication.processEvents()
        warm_busy = bool(window._warm_queue) or (
            getattr(window, "_warm_timer", None) is not None
            and window._warm_timer.isActive()
        )
        scans_busy = any(
            getattr(s, "_scan_dirty", False)
            or getattr(s, "_scan_state", None) is not None
            for s in window.store.segments
            if not window.store.is_cold(s)
        )
        if not warm_busy and not scans_busy:
            time.sleep(0.1)
            QApplication.processEvents()
            return True
        time.sleep(0.02)
    return False


def spin(ms):
    end = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < end:
        QApplication.processEvents()
        time.sleep(0.01)


def main():
    _app = QApplication(sys.argv)
    html = "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(BLOCKS)
    )
    print(
        f"=== cold-300k probe · {BLOCKS:,} blocks · gate {RSS_GATE_MB:.0f} MB ===",
        flush=True,
    )
    store = SegmentStore(html)
    window = SegmentedWindow(store, cold_window=True)
    window.resize(1100, 850)
    window.show()
    QApplication.processEvents()
    if not settle(store.segments):
        print("PROBE BROKEN: scans did not settle", flush=True)
        return
    total = store.total_pages()
    print(f"built: segments={len(store.segments)} · pages={total:,}", flush=True)

    results = []
    for label, page in (("head", 1), ("middle", total // 2), ("tail", total - 5)):
        window._active_seg = None
        window.scroll_to_page(page)
        QApplication.processEvents()
        window.scroll_to_page(page)
        QApplication.processEvents()
        spin(800)  # debounce
        if not wait_rebalance(window):
            print(f"PROBE BROKEN: rebalance never drained at {label}", flush=True)
            return
        if not settle([s for s in store.segments if not store.is_cold(s)]):
            print(f"PROBE BROKEN: warm scans did not settle at {label}", flush=True)
            return
        r = rss_mb()
        cold = sum(1 for s in store.segments if store.is_cold(s))
        ok = r <= RSS_GATE_MB
        results.append(ok)
        print(
            f"{'PASS' if ok else 'FAIL'}  {label:6s}: rss={r:,.0f} MB ·"
            f" cold={cold}/{len(store.segments)} · pages={store.total_pages():,}",
            flush=True,
        )

    window.close()
    if all(results):
        print("COLD-300K PROBE OK", flush=True)
    else:
        print("PROBE BROKEN", flush=True)


if __name__ == "__main__":
    main()
