# probe_replace_prefilter.py - replace gates for the cold-segment prefilter.

import os
import sys
import tempfile
import time

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 100_000


def big_html(blocks=BLOCKS):
    return "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(blocks)
    )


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


def pump_replace(view, needle, repl, timeout=300.0):
    """Starts an async replace and runs the loop until it reports.
    Returns (count, elapsed_ms)."""
    state = {"done": False, "count": -1}

    def _done(count):
        state["done"] = True
        state["count"] = count

    view.replaceFinished.connect(_done)
    view.replace_all_async(needle, repl)
    t0 = time.perf_counter()
    deadline = t0 + timeout
    while time.perf_counter() < deadline:
        QCoreApplication.processEvents()
        if state["done"]:
            break
        time.sleep(0.005)
    view.replaceFinished.disconnect(_done)
    return state["count"], (time.perf_counter() - t0) * 1000.0


def cold_all(store):
    for s in store.segments:
        store.cool(s)


def warmed_count(store):
    return sum(1 for s in store.segments if not store.is_cold(s))


def needle_absent_everywhere(store, needle):
    """Direct check: the needle occurs in NO segment. Warm docs, cold
    html caches and lazy mmap byte ranges are all inspected -- a
    taster miss must never hide a real occurrence."""
    needle_b = needle.encode("utf-8")
    for s in store.segments:
        if not store.is_cold(s):
            if needle in s.document().toPlainText():
                return False
            continue
        entry = store._cold[id(s)]
        if "html" in entry:
            if needle in entry["html"]:
                return False
        else:
            mm = store._mmap
            if mm is not None:
                off, ln = entry["off"], entry["ln"]
                if mm.find(needle_b, off, off + ln) != -1:
                    return False
    return True


def t1_t2_t5(problems):
    print(f"=== replace probe · {BLOCKS:,} blocks ===", flush=True)
    store = SegmentStore(big_html(), wait=True)
    if not pump_scans(store):
        problems.append("scans did not settle")
        return None
    view = SegmentedWindow(store, cold_window=False)
    cold_all(store)

    count, ms = pump_replace(view, "zzz-not-present-anywhere", "QQQ")
    w = warmed_count(store)
    if count != 0 or w != 0:
        problems.append(f"failed (count={count}, warmed={w})")
    else:
        print(f"PASS no-needle: warmed=0, count=0 · {ms:.0f} ms", flush=True)

    needle = "filler paragraph 99999"
    repl = "REPLACED-99999"
    # The DEMO flow: the user sits on the page the replace will touch.
    cand = [s for s in store.segments if store.segment_may_contain(s, needle)]
    if len(cand) != 1:
        problems.append(f"taster candidates={len(cand)} (want 1)")
        return store
    view.activate_page(store.first_page_of(cand[0]))
    count, ms = pump_replace(view, needle, repl)
    w = warmed_count(store)
    hits = sum(
        s.document().toPlainText().count(repl)
        for s in store.segments
        if not store.is_cold(s)
    )
    ok = count == 1 and w == 1 and hits == 1 and needle_absent_everywhere(store, needle)
    if not ok:
        problems.append(f"failed (count={count}, warmed={w}, repl_hits={hits})")
    else:
        print(
            f"PASS sparse: warmed=1, count=1, needle gone · {ms:.0f} ms",
            flush=True,
        )

    # pump the touched segment's post-edit scan first, so cool()'s
    # refusal is undo-based, not scan-based.
    pump_scans(store)
    touched = [s for s in store.segments if not store.is_cold(s)]
    undo_ok = len(touched) == 1 and touched[0].document().isUndoAvailable()
    cool_ret = store.cool(touched[0]) if touched else True
    if not undo_ok or cool_ret or warmed_count(store) != 1:
        problems.append(f"failed (touched={len(touched)}, cool_returned={cool_ret})")
    else:
        print("PASS undo: touched undo-bearing, cool() refused (undo)", flush=True)
    return store


def t4_mmap(store, problems):
    path = os.path.join(tempfile.gettempdir(), "replace_probe.segdoc4")
    store.save(path)
    loaded = SegmentStore.load(path, early_cool=True)
    view = SegmentedWindow(loaded, cold_window=False)
    # Unique needle: bare "filler paragraph 500" PREFIX-matches 111
    needle = "filler paragraph 500 with"
    count, ms = pump_replace(view, needle, "REPLACED-500")
    w = warmed_count(loaded)
    ok = count == 1 and w == 1 and needle_absent_everywhere(loaded, needle)
    if ok:
        # The warmed candidate carries undo (a cold-path
        # replace is undoable per segment, like the delete path).
        cand = [s for s in loaded.segments if not loaded.is_cold(s)]
        if len(cand) != 1 or not cand[0].document().isUndoAvailable():
            ok = False
            problems.append("warmed candidate not undo-bearing")
    if not ok:
        problems.append(f"failed (count={count}, warmed={w})")
    else:
        print(
            f"PASS mmap: warmed=1, count=1, needle gone, undo ok · {ms:.0f} ms",
            flush=True,
        )


def t3_dense(problems):
    store = SegmentStore(big_html(), wait=True)
    if not pump_scans(store):
        problems.append("scans did not settle")
        return
    view = SegmentedWindow(store, cold_window=False)
    cold_all(store)
    count, ms = pump_replace(view, "filler", "XX")
    w = warmed_count(store)
    if count != BLOCKS or w != len(store.segments):
        problems.append(f"failed (count={count}, warmed={w})")
    else:
        print(
            f"PASS dense: warmed={w}, count={count:,} · {ms:.0f} ms"
            "  (honest cost -- the dense limit stays, now measured)",
            flush=True,
        )


def main():
    _app = QApplication(sys.argv)
    problems = []
    store = t1_t2_t5(problems)
    if store is not None:
        t4_mmap(store, problems)
    t3_dense(problems)
    print(f"PROBLEMS: {len(problems)}", flush=True)
    for p in problems:
        print(f"  RED: {p}", flush=True)
    if not problems:
        print("REPLACE PROBE OK", flush=True)


if __name__ == "__main__":
    main()
