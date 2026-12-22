# probe_cold_cycle.py - gate: cool->warm round-trip identity.

import gc
import hashlib
import sys
import time

import psutil
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 100_000  # 5 segments


def sha(t):
    return hashlib.sha256(t.encode("utf-8")).hexdigest()[:12]


def rss_mb():
    gc.collect()
    time.sleep(0.05)
    return psutil.Process().memory_info().rss / (1024 * 1024)


def build_html(blocks):
    return "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(blocks)
    )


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


def main():
    _app = QApplication(sys.argv)
    print(f"=== cold-cycle probe · {BLOCKS:,} blocks ===", flush=True)
    store = SegmentStore(build_html(BLOCKS))
    window = SegmentedWindow(store)
    window.resize(1100, 850)
    window.show()
    QApplication.processEvents()
    if not settle(store.segments):
        print("PROBE BROKEN: scans did not settle", flush=True)
        return

    blocks_before = [s.document().blockCount() for s in store.segments]
    pages_before = [s.get_page_count() for s in store.segments]
    texts_before = [sha(s.document().toPlainText()) for s in store.segments]
    page_at_before = store.page_at(2000)
    first_before = [store.first_page_of(s) for s in store.segments]
    total_before = store.total_pages()

    seg3 = store.segments[3]
    r0 = rss_mb()
    t0 = time.perf_counter()
    ok_cool = store.cool(seg3)
    cool_ms = (time.perf_counter() - t0) * 1000.0
    r1 = rss_mb()
    g1 = ok_cool and store.is_cold(seg3) and seg3.document().blockCount() <= 1
    print(
        f"{'PASS' if g1 else 'FAIL'}  cool: {cool_ms:.0f} ms ·"
        f" rss {r0:,.0f} -> {r1:,.0f} MB (delta {r1 - r0:+,.0f})",
        flush=True,
    )

    # page math cold
    page_at_cold = store.page_at(2000)
    first_cold = [store.first_page_of(s) for s in store.segments]
    total_cold = store.total_pages()
    g4 = (
        total_cold == total_before
        and page_at_cold[0] is page_at_before[0]
        and page_at_cold[1] == page_at_before[1]
        and first_cold == first_before
    )
    print(
        f"{'PASS' if g4 else 'FAIL'}  page math cold: total={total_cold:,}"
        f" (was {total_before:,})",
        flush=True,
    )

    # idempotent
    ok_twice = store.cool(seg3)
    g3 = ok_twice and len([k for k in store._cold if k == id(seg3)]) == 1
    print(f"{'PASS' if g3 else 'FAIL'}  cool idempotent", flush=True)

    # warm restores identity
    t0 = time.perf_counter()
    try:
        store.warm(seg3)
        warm_err = None
    except RuntimeError as exc:
        warm_err = str(exc)
    warm_ms = (time.perf_counter() - t0) * 1000.0
    if not settle([seg3]):
        print("PROBE BROKEN: warm-up scans did not settle", flush=True)
        return
    blocks_after = [s.document().blockCount() for s in store.segments]
    pages_after = [s.get_page_count() for s in store.segments]
    texts_after = [sha(s.document().toPlainText()) for s in store.segments]
    g2 = (
        warm_err is None
        and blocks_after[3] == blocks_before[3]
        and pages_after[3] == pages_before[3]
        and texts_after[3] == texts_before[3]
        and blocks_after == blocks_before
        and texts_after == texts_before
    )
    print(
        f"{'PASS' if g2 else 'FAIL'}  warm identity: blocks"
        f" {blocks_after[3]:,}/{blocks_before[3]:,} · pages"
        f" {pages_after[3]:,}/{pages_before[3]:,} · sha match"
        f"{' ' if g2 else ' MISMATCH'} · {warm_ms:.0f} ms",
        flush=True,
    )
    if warm_err:
        print(f"  warm error: {warm_err}", flush=True)

    # honest RSS accounting
    r2 = rss_mb()
    print(
        f"rss: warm-all {r1:,.0f} -> after-cool+warm {r2:,.0f} MB"
        f" (net {r2 - r0:+,.0f} MB vs cool point)",
        flush=True,
    )

    window.close()
    if g1 and g2 and g3 and g4:
        print("COLD-CYCLE PROBE OK", flush=True)
    else:
        print("PROBE BROKEN", flush=True)


if __name__ == "__main__":
    main()
