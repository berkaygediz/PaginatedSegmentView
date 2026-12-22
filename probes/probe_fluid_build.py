# probe_fluid_build.py - fluid build gate: wait=False builds the SAME store as

import hashlib
import sys
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentStore

BLOCKS = 100_000


def sha(t):
    return hashlib.sha256(t.encode("utf-8")).hexdigest()[:12]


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


def snapshot(store):
    return (
        len(store.segments),
        [s.document().blockCount() for s in store.segments],
        store.total_pages(),
        [sha(s.document().toPlainText()) for s in store.segments],
    )


def main():
    _app = QApplication(sys.argv)
    html = build_html(BLOCKS)
    print(f"=== fluid build fluid build probe · {BLOCKS:,} blocks ===", flush=True)

    # ---- reference: wait=True (the old synchronous path)
    t0 = time.perf_counter()
    ref = SegmentStore(html, wait=True)
    ref_ms = (time.perf_counter() - t0) * 1000.0
    if not settle(ref.segments):
        print("PROBE BROKEN: reference scans did not settle", flush=True)
        return
    ref_snap = snapshot(ref)
    print(
        f"REF  wait=True: built in {ref_ms / 1000.0:.1f} s"
        f" · segments={ref_snap[0]} · pages={ref_snap[2]:,}",
        flush=True,
    )
    for s in ref.segments:
        s.deleteLater()
    del ref

    # ---- fluid: wait=False + watchdog
    gaps = []
    last = [time.perf_counter()]

    def tick():
        now = time.perf_counter()
        gaps.append((now - last[0]) * 1000.0)
        last[0] = now

    dog = QTimer()
    dog.setInterval(50)
    dog.timeout.connect(tick)
    dog.start()

    t0 = time.perf_counter()
    store = SegmentStore(html, wait=False)
    open_ms = (time.perf_counter() - t0) * 1000.0
    done = [False]
    if store.buildFinished is not None:
        store.buildFinished.connect(lambda: done.__setitem__(0, True))
    deadline = time.perf_counter() + 300.0
    while time.perf_counter() < deadline and not done[0]:
        QApplication.processEvents()
        time.sleep(0.005)
    dog.stop()
    total_ms = (time.perf_counter() - t0) * 1000.0
    if not settle(store.segments):
        print("PROBE BROKEN: fluid scans did not settle", flush=True)
        return
    fluid_snap = snapshot(store)

    # watchdog: ignore the ONE declared sync header (parse+boundaries,
    # happens inside the constructor, before the timer exists)
    body_gaps = [g for g in gaps if g > 500]
    print(
        f"FLUID wait=False: constructor {open_ms / 1000.0:.1f} s (declared"
        f" sync header) · total {total_ms / 1000.0:.1f} s ·"
        f" body freezes >500 ms: {len(body_gaps)}"
        f"{f' max={max(body_gaps):.0f} ms' if body_gaps else ''}",
        flush=True,
    )

    ok1 = fluid_snap[0] == ref_snap[0]
    ok2 = fluid_snap[1] == ref_snap[1]
    ok3 = fluid_snap[2] == ref_snap[2]
    ok4 = fluid_snap[3] == ref_snap[3]
    ok5 = len(body_gaps) == 0
    print(
        f"{'PASS' if ok1 else 'FAIL'}  I1 segment count: {fluid_snap[0]} vs {ref_snap[0]}",
        flush=True,
    )
    print(
        f"{'PASS' if ok2 else 'FAIL'}  I2 per-segment blocks: {fluid_snap[1]} vs {ref_snap[1]}",
        flush=True,
    )
    print(
        f"{'PASS' if ok3 else 'FAIL'}  I3 total pages: {fluid_snap[2]} vs {ref_snap[2]}",
        flush=True,
    )
    ok4s = all(a == b for a, b in zip(fluid_snap[3], ref_snap[3])) and len(
        fluid_snap[3]
    ) == len(ref_snap[3])
    print(
        f"{'PASS' if ok4 and ok4s else 'FAIL'}  I4 per-segment text sha: match={ok4s}",
        flush=True,
    )
    print(f"{'PASS' if ok5 else 'FAIL'}  F1 no body freeze >500 ms", flush=True)

    for s in store.segments:
        s.deleteLater()
    if ok1 and ok2 and ok3 and ok4 and ok4s and ok5:
        print("FLUID BUILD PROBE OK", flush=True)
    else:
        print("PROBE BROKEN", flush=True)


if __name__ == "__main__":
    main()
