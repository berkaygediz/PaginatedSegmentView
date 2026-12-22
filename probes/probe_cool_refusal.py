# probe_cool_refusal.py - gate: an undo-bearing segment (undo)

import sys
import time

from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 100_000


def main():
    app = QApplication(sys.argv)
    html = "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(BLOCKS)
    )
    store = SegmentStore(html, wait=True)
    deadline = time.perf_counter() + 60.0
    while time.perf_counter() < deadline:
        app.processEvents()
        if all(
            not getattr(s, "_scan_dirty", False)
            and getattr(s, "_scan_state", None) is None
            for s in store.segments
        ):
            break
        time.sleep(0.02)

    win = SegmentedWindow(store, cold_window=True)
    win.resize(1100, 850)
    win.show()
    app.processEvents()

    problems = 0
    segs = store.segments

    # ---- A1: initial rest rebalance cools the far segments ----------
    deadline = time.perf_counter() + 1.5
    while time.perf_counter() < deadline:
        app.processEvents()
        time.sleep(0.02)
    cold0 = [store.is_cold(s) for s in segs]
    if cold0 == [False, False, True, True, True]:
        print("PASS  A1 initial rebalance: warm=[0,1] cold=[2,3,4]")
    else:
        problems += 1
        print(f"FAIL  A1 initial rebalance: cold={cold0}")

    # ---- A2: - activate a COLD segment, type one char ----------
    win.activate_page(2300)  # 0-based global page -> seg3
    seg3 = segs[3]
    app.processEvents()
    cursor = seg3.textCursor()
    cursor.setPosition(0)
    cursor.insertText("x")
    if (
        win._active_seg is seg3
        and not store.is_cold(seg3)
        and seg3.document().isUndoAvailable()
    ):
        print("PASS  A2 activation: seg3 warmed, editable, undo recorded")
    else:
        problems += 1
        print(
            f"FAIL  A2 activation: active-is-seg3={win._active_seg is seg3}"
            f" cold={store.is_cold(seg3)}"
            f" undo={seg3.document().isUndoAvailable()}"
        )

    # ---- A3: the refusal must not flood ------------------------------
    calls = {"n": 0}
    base_cool = store.cool

    def counting_cool(seg):
        calls["n"] += 1
        return base_cool(seg)

    store.cool = counting_cool
    win.verticalScrollBar().setValue(1)  # arm the rest rebalance
    deadline = time.perf_counter() + 2.5
    while time.perf_counter() < deadline:
        app.processEvents()
        time.sleep(0.02)
    if calls["n"] <= 3:
        print(
            f"PASS  A3 no flood: cool calls={calls['n']} in 2.5 s"
            " (field flood was ~2,000 calls/2m16s)"
        )
    else:
        problems += 1
        print(f"FAIL  A3 flood: cool calls={calls['n']} in 2.5 s")

    # ---- A4: undo integrity held --------------------------------------
    if not store.is_cold(seg3) and seg3.document().isUndoAvailable():
        print("PASS  A4 undo: undo-bearing seg3 still warm, undo intact")
    else:
        problems += 1
        print("FAIL  A4 undo: seg3 lost warm state or undo")

    print(f"PROBLEMS: {problems}")
    if problems == 0:
        print("COOL-REFUSAL PROBE OK")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
