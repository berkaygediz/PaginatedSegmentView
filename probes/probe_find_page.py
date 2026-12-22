# probe_find_page.py - gate: find_next must scroll to the page

import sys
import time

from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 100_000
SEG_BLOCKS = 25_000


def first_para(seg_idx):
    return 0 if seg_idx == 0 else seg_idx * SEG_BLOCKS - 1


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

    win = SegmentedWindow(store)
    win.resize(1100, 850)
    win.show()
    app.processEvents()
    print(f"baseline: pages={store.total_pages():,} segments={len(store.segments)}")

    problems = 0

    def current_page_1based():
        step = win._step
        center = win.verticalScrollBar().value() + win.viewport().height() / 2
        return max(1, min(int(center / step) + 1, store.total_pages()))

    def expect_1based(seg_idx, para):
        seg = store.segments[seg_idx]
        off = para - first_para(seg_idx)
        pages = seg.get_page_count()
        blocks = seg.document().blockCount()
        in_seg = int(off * pages / max(1, blocks))
        return store.first_page_of(seg) + in_seg + 1

    # ---- warm path - unique needle in seg3 (para 90000) -------------
    needle = "filler paragraph 90000 with"
    found = win.find_next(needle)
    seg3 = store.segments[3]
    want = expect_1based(3, 90_000)
    got = current_page_1based()
    if found and win._active_seg is seg3 and abs(got - want) <= 5:
        print(f"PASS  warm hit: page {got:,} (expect ~{want:,}) · active seg 3")
    else:
        problems += 1
        print(
            f"FAIL  warm hit: found={found} page {got:,} (expect ~{want:,})"
            f" · active-is-seg3={win._active_seg is seg3}"
        )

    # ---- cold path - cool everything, hit para 5000 in seg0 ---------
    for s in store.segments:
        store.cool(s)
    needle2 = "filler paragraph 5000 with"
    found2 = win.find_next(needle2)
    seg0 = store.segments[0]
    want2 = expect_1based(0, 5_000)
    got2 = current_page_1based()
    sel = seg0.textCursor().selectedText()
    if found2 and win._active_seg is seg0 and abs(got2 - want2) <= 5 and needle2 in sel:
        print(f"PASS  cold hit: page {got2:,} (expect ~{want2:,}) · needle at caret")
    else:
        problems += 1
        print(
            f"FAIL  cold hit: found={found2} page {got2:,} (expect ~{want2:,})"
            f" · active-is-seg0={win._active_seg is seg0} · sel={sel[:40]!r}"
        )

    # ---- not-found walks every segment without crashing --------------
    found3 = win.find_next("zzqqxx")
    if found3 is False:
        print("PASS  not-found returns False (no crash)")
    else:
        problems += 1
        print(f"FAIL  not-found returned {found3}")

    print(f"PROBLEMS: {problems}")
    if problems == 0:
        print("FIND-PAGE PROBE OK")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
