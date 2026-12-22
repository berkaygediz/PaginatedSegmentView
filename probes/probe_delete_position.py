# probe_delete_position.py - v2: whole-document delete+undo from ANY

import argparse
import bisect
import sys
import time

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 100_000  # 5 segments: 4 full + 1-block tail
POSITIONS = {"start": 0, "middle": 2, "second-last": 3, "last": 4}


def build_html(blocks):
    return "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(blocks)
    )


def settle(window, seconds=180.0):
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        QApplication.processEvents()
        pending = any(
            getattr(s, "_scan_dirty", False)
            or getattr(s, "_scan_state", None) is not None
            for s in window.store.segments
        )
        if pending:
            time.sleep(0.02)
        else:
            return True
    return False


def activate_mid(window, seg):
    doc = seg.document()
    cursor = QTextCursor(doc)
    cursor.setPosition(max(1, doc.characterCount() // 2))
    seg.setTextCursor(cursor)
    base = window.store.first_page_of(seg)
    rect = doc.documentLayout().blockBoundingRect(cursor.block())
    j = bisect.bisect_right(seg._page_breaks, rect.y()) - 1
    j = max(0, min(j, seg.get_page_count() - 1))
    window.activate_page(base + j)
    window.scroll_to_page(base + j)
    QApplication.processEvents()
    seg.setFocus()
    QApplication.processEvents()
    cr = seg.cursorRect().center()
    QTest.mouseClick(
        seg,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(max(1, cr.x()), max(1, cr.y())),
    )
    QApplication.processEvents()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pos", choices=sorted(POSITIONS), required=True)
    args = ap.parse_args()
    seg_idx = POSITIONS[args.pos]

    _app = QApplication(sys.argv)
    print(f"=== v2 · {args.pos} · {BLOCKS:,} blocks ===", flush=True)
    store = SegmentStore(build_html(BLOCKS))
    window = SegmentedWindow(store)
    window.resize(1100, 850)
    window.show()
    QApplication.processEvents()
    if not settle(window):
        print(f"PROBE BROKEN ({args.pos}): scans did not settle", flush=True)
        return
    if seg_idx >= len(store.segments):
        seg_idx = len(store.segments) - 1
    print(
        f"  segments={len(store.segments)} "
        f"blocks={[s.document().blockCount() for s in store.segments]}",
        flush=True,
    )
    seg = store.segments[seg_idx]
    activate_mid(window, seg)
    base_pages = store.total_pages()

    QTest.keyClick(seg, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    QTest.keyClick(seg, Qt.Key.Key_Backspace)
    QApplication.processEvents()
    if not settle(window):
        print(f"PROBE BROKEN ({args.pos}): post-delete settle", flush=True)
        return
    deleted = store.total_pages()

    QTest.keyClick(seg, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    if not settle(window):
        print(f"PROBE BROKEN ({args.pos}): post-undo settle", flush=True)
        return
    restored = store.total_pages()
    segs_back = len(store.segments)

    ok = (
        deleted == 1
        and restored == base_pages
        and segs_back == len(POSITIONS)
        or (deleted == 1 and restored == base_pages and segs_back == 5)
    )
    print(
        f"{'PASS' if ok else 'FAIL'}  {args.pos:13s}: {base_pages} -> {deleted} -> "
        f"{restored} (segs={segs_back})",
        flush=True,
    )
    window.close()
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
