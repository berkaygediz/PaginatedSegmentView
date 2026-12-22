# probe_prefilter_find.py - prefilter gates: taster correctness + async find.

import os
import sys
import tempfile
import time

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

MATRIX_HTML = (
    "<p>filler paragraph zero with plain running text</p>"
    "<p>the plain needle lives here: filler paragraph 42</p>"
    "<p>inline split: needle <b>split</b> word</p>"
    "<p>entity trap: R&amp;D budget meeting</p>"
    "<p>CASE trap: FILLER PARAGRAPH LOUD</p>"
    "<p>Turkish trap: İstanbul ve İSTANBUL</p>"
)

NEEDLES = [
    "filler paragraph 42",
    "needle split word",
    "R&D budget",
    "filler paragraph loud",
    "istanbul",
    "ISTANBUL",
    "zzz-absent-everywhere",
]


def pump_scans(store, timeout=30.0):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        QCoreApplication.processEvents()
        if all(
            not getattr(s, "_scan_dirty", False)
            and getattr(s, "_scan_state", None) is None
            for s in store.segments
        ):
            return True
        time.sleep(0.01)
    return False


def pump_find(view, needle, timeout=60.0):
    """Starts an async find and runs the loop until it reports.
    Returns (found, elapsed_ms)."""
    state = {"done": False, "found": False}

    def _done(found):
        state["done"] = True
        state["found"] = found

    view.findFinished.connect(_done)
    view.find_next_async(needle)
    t0 = time.perf_counter()
    deadline = t0 + timeout
    while time.perf_counter() < deadline:
        QCoreApplication.processEvents()
        if state["done"]:
            break
        time.sleep(0.005)
    view.findFinished.disconnect(_done)
    return state["found"], (time.perf_counter() - t0) * 1000.0


def big_html(blocks=100_000):
    return "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(blocks)
    )


def t1_matrix(problems):
    store = SegmentStore(MATRIX_HTML, wait=True)
    if not pump_scans(store):
        problems.append("scans did not settle")
        return
    seg = store.segments[0]
    truth = {}
    for needle in NEEDLES:
        truth[needle] = not seg.document().find(needle).isNull()
    if not store.cool(seg):
        problems.append("cool() refused (scan guard)")
        return
    for needle in NEEDLES:
        verdict = store.segment_may_contain(seg, needle)
        note = "" if truth[needle] == verdict else "  (false positive: allowed)"
        if truth[needle] and not verdict:
            problems.append(f"FALSE NEGATIVE: {needle!r}")
        tag = "hit " if truth[needle] else "miss"
        print(
            f"{tag} {needle!r:30} truth={truth[needle]} taster={verdict}{note}",
            flush=True,
        )


def t2_t3_async(problems):
    print("=== prefilter async probe · 100,000 blocks ===", flush=True)
    store = SegmentStore(big_html(), wait=True)
    if not pump_scans(store):
        problems.append("scans did not settle")
        return
    view = SegmentedWindow(store, cold_window=False)

    found, ms = pump_find(view, "filler paragraph 500")
    seg0 = store.segments[0]
    selected = seg0.textCursor().selectedText()
    if not found or view._active_seg is not seg0 or selected != "filler paragraph 500":
        problems.append(f"warm hit failed (found={found}, sel={selected!r})")
    else:
        print(f"PASS warm hit: caret/segment ok · {ms:.0f} ms", flush=True)

    needle_late = "filler paragraph 99999"
    cools = [store.cool(s) for s in store.segments]
    print(f"    diag: cool results={cools}", flush=True)
    for i, s in enumerate(store.segments):
        verdict = store.segment_may_contain(s, needle_late)
        print(f"    diag: taster[{i}]={verdict} cold={store.is_cold(s)}", flush=True)
    found, ms = pump_find(view, needle_late)
    warmed = [s for s in store.segments if not store.is_cold(s)]
    active = view._active_seg
    # H3 fix: no hardcoded segment index (the diag proved the needle
    ok = (
        found
        and len(warmed) == 1
        and active is not None
        and warmed[0] is active
        and active.textCursor().selectedText() == needle_late
    )
    if not ok:
        problems.append(f"cold hit failed (found={found}, warmed={len(warmed)})")
    else:
        hit_idx = store.segments.index(active)
        print(
            f"PASS cold hit: warmed=1/5, hit seg {hit_idx} · {ms:.0f} ms",
            flush=True,
        )

    for s in store.segments:
        store.cool(s)
    found, ms = pump_find(view, "zzz-not-present-anywhere")
    warmed = [s for s in store.segments if not store.is_cold(s)]
    if found or warmed:
        problems.append(f"no-needle failed (found={found}, warmed={len(warmed)})")
    else:
        print(f"PASS no-needle: warmed=0/5 · {ms:.0f} ms", flush=True)


def t4_mmap(problems):
    path = os.path.join(tempfile.gettempdir(), "k7_probe.segdoc4")
    store = SegmentStore(big_html(), wait=True)
    pump_scans(store)
    store.save(path)
    loaded = SegmentStore.load(path, early_cool=True)
    view = SegmentedWindow(loaded, cold_window=False)

    found, ms = pump_find(view, "filler paragraph 500")
    warmed = [s for s in loaded.segments if not loaded.is_cold(s)]
    if not found or len(warmed) != 1:
        problems.append(f"mmap hit failed (found={found}, warmed={len(warmed)})")
    else:
        print(f"PASS mmap hit: warmed=1/5 · {ms:.0f} ms", flush=True)

    before = sum(1 for s in loaded.segments if not loaded.is_cold(s))
    found, ms = pump_find(view, "zzz-not-present-anywhere")
    after = sum(1 for s in loaded.segments if not loaded.is_cold(s))
    if found or after != before:
        problems.append(
            f"mmap no-needle failed (found={found}, warms={after - before})"
        )
    else:
        print(f"PASS mmap no-needle: no new warms · {ms:.0f} ms", flush=True)


def main():
    _app = QApplication(sys.argv)  # reference kept alive (F841-safe)
    problems = []
    t1_matrix(problems)
    t2_t3_async(problems)
    t4_mmap(problems)
    print(f"PROBLEMS: {len(problems)}", flush=True)
    for p in problems:
        print(f"  RED: {p}", flush=True)
    if not problems:
        print("prefilter FIND PROBE OK", flush=True)


if __name__ == "__main__":
    main()
