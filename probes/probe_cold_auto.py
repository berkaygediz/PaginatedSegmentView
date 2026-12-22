# probe_cold_auto.py - v2 gate: one-shot rebalance after rest.

import gc
import hashlib
import sys
import time

import psutil
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 100_000


def sha(t):
    return hashlib.sha256(t.encode("utf-8")).hexdigest()[:12]


def rss_mb():
    gc.collect()
    time.sleep(0.05)
    return psutil.Process().memory_info().rss / (1024 * 1024)


def settle(segs, timeout=180.0):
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


def wait_rebalance(window, timeout=60.0):
    """Wait until warm queue + timer drain AND scans settle."""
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
            # let the cool chain finish its last hop
            time.sleep(0.1)
            QApplication.processEvents()
            return True
        time.sleep(0.02)
    return False


def spin(app_ms=800):
    """Alive-spin: keeps the event loop ticking (no fake watchdog gaps,
    the debounce CAN fire during the wait)."""
    end = time.perf_counter() + app_ms / 1000.0
    while time.perf_counter() < end:
        QApplication.processEvents()
        time.sleep(0.01)


def dump_state(store):
    parts = []
    for i, s in enumerate(store.segments):
        if store.is_cold(s):
            parts.append(f"seg{i}=C")
        else:
            parts.append(f"seg{i}=W({s.document().blockCount():,})")
    return " ".join(parts)


def main():
    _app = QApplication(sys.argv)
    html = "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(BLOCKS)
    )
    gaps = []
    phase = ["setup"]
    last = [time.perf_counter()]

    def tick():
        now = time.perf_counter()
        gap = (now - last[0]) * 1000.0
        if gap > 300:
            gaps.append((gap, phase[0]))
        last[0] = now

    dog = QTimer()
    dog.setInterval(50)
    dog.timeout.connect(tick)

    phase[0] = "build"
    store = SegmentStore(html)
    window = SegmentedWindow(store, cold_window=True)
    window.resize(1100, 850)
    window.show()
    QApplication.processEvents()
    if not settle(store.segments):
        print("PROBE BROKEN: scans did not settle", flush=True)
        return
    ref = {
        id(s): (s.document().blockCount(), sha(s.document().toPlainText()))
        for s in store.segments
    }
    total0 = store.total_pages()

    dog.start()
    last[0] = time.perf_counter()  # measure from HERE (not before the build)
    phase[0] = "a1-rest"
    spin(800)  # debounce fires at page 1
    cold_now = sum(1 for s in store.segments if store.is_cold(s))
    a1 = total0 == store.total_pages() == 3033 and cold_now >= 2
    print(
        f"{'PASS' if a1 else 'FAIL'}  A1 head: {dump_state(store)} ·"
        f" total={store.total_pages():,} · rss={rss_mb():,.0f} MB",
        flush=True,
    )

    # A3: jump to page 2500 (segment ~3)
    phase[0] = "a3-jump"
    window.scroll_to_page(2500)
    phase[0] = "a3-rebalance"
    # the 400 ms debounce must fire FIRST (wait_rebalance returns
    # instantly while the warm queue is still empty)
    spin(800)
    if not wait_rebalance(window):
        print(
            f"PROBE BROKEN: rebalance never drained · {dump_state(store)}", flush=True
        )
        return
    if not settle([s for s in store.segments if not store.is_cold(s)]):
        print("PROBE BROKEN: warm-up scans did not settle", flush=True)
        return
    seg3 = store.segments[3]
    if store.is_cold(seg3):
        b_ref, s_ref = ref[id(seg3)]
        print(
            f"FAIL  A3 seg3 still cold · {dump_state(store)} ·"
            f" queue={len(window._warm_queue)}",
            flush=True,
        )
        a3 = False
    else:
        b_ref, s_ref = ref[id(seg3)]
        got_b = seg3.document().blockCount()
        got_s = sha(seg3.document().toPlainText())
        a3 = got_b == b_ref and got_s == s_ref and store.total_pages() == 3033
        print(
            f"{'PASS' if a3 else 'FAIL'}  A3 mid: {dump_state(store)} ·"
            f" seg3 blocks {got_b:,}/{b_ref:,} sha {'ok' if got_s == s_ref else 'MISMATCH'}"
            f" · total={store.total_pages():,} · rss={rss_mb():,.0f} MB",
            flush=True,
        )

    # A4: back to page 1 - DEACTIVATE first: an active segment's
    phase[0] = "a4-jump"
    window._active_seg = None
    window.scroll_to_page(1)
    QApplication.processEvents()
    window.scroll_to_page(1)
    QApplication.processEvents()
    phase[0] = "a4-rebalance"
    spin(800)
    if not wait_rebalance(window):
        print("PROBE BROKEN: back-rebalance never drained", flush=True)
        return
    if not settle([s for s in store.segments if not store.is_cold(s)]):
        print("PROBE BROKEN: re-warm scans did not settle", flush=True)
        return
    seg0 = store.segments[0]
    b_ref0, s_ref0 = ref[id(seg0)]
    a4 = (
        not store.is_cold(seg0)
        and seg0.document().blockCount() == b_ref0
        and sha(seg0.document().toPlainText()) == s_ref0
        and store.total_pages() == 3033
    )
    print(
        f"{'PASS' if a4 else 'FAIL'}  A4 head back: {dump_state(store)} ·"
        f" seg0 blocks {seg0.document().blockCount():,}/{b_ref0:,} ·"
        f" total={store.total_pages():,} · rss={rss_mb():,.0f} MB",
        flush=True,
    )

    dog.stop()
    print("A5 freeze report (gap>300ms, phase-labeled):", flush=True)
    if gaps:
        for g, p in sorted(gaps, reverse=True)[:5]:
            print(f"   {g:7.0f} ms  @ {p}", flush=True)
        mx = max(g for g, _ in gaps)
    else:
        mx = 0
        print("   none", flush=True)

    window.close()
    if a1 and a3 and a4:
        print(
            f"COLD-AUTO PROBE OK  (largest freeze {mx:.0f} ms - recorded)",
            flush=True,
        )
    else:
        print("PROBE BROKEN", flush=True)


if __name__ == "__main__":
    main()
