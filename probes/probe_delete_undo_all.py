# probe_delete_undo_all.py - Word-flow gate: whole-document delete

import bisect
import sys
import time

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 75_000  # 4 segments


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
    cursor.setPosition(doc.characterCount() // 2)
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


def check(label, got, want):
    ok = got == want
    print(f"{'PASS' if ok else 'FAIL'}  {label}: got={got} want={want}", flush=True)
    return ok


def main():
    _app = QApplication(sys.argv)
    print(f"=== Word-flow probe · {BLOCKS:,} blocks ===", flush=True)
    store = SegmentStore(build_html(BLOCKS))
    window = SegmentedWindow(store)
    window.resize(1100, 850)
    window.show()
    QApplication.processEvents()
    if not settle(window):
        print("PROBE BROKEN: scans did not settle", flush=True)
        return
    seg0 = store.segments[0]
    activate_mid(window, seg0)

    ok1 = check("baseline segments", len(store.segments), 4)
    base_pages = store.total_pages()
    base_blocks = [s.document().blockCount() for s in store.segments]
    print(f"  baseline: pages={base_pages:,} blocks={base_blocks}", flush=True)

    QTest.keyClick(seg0, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    QTest.keyClick(seg0, Qt.Key.Key_Backspace)
    QApplication.processEvents()
    if not settle(window):
        print("PROBE BROKEN: post-delete scans did not settle", flush=True)
        return
    ok2 = check("delete-all -> ONE page", store.total_pages(), 1)

    QTest.keyClick(seg0, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    if not settle(window):
        print("PROBE BROKEN: post-undo scans did not settle", flush=True)
        return
    ok3 = check("Ctrl+Z -> whole doc back", store.total_pages(), base_pages)

    QTest.keyClick(seg0, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    if not settle(window):
        print("PROBE BROKEN: post-redo scans did not settle", flush=True)
        return
    ok4 = check("Ctrl+Y -> one page again", store.total_pages(), 1)

    QTest.keyClick(seg0, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    if not settle(window):
        print("PROBE BROKEN: post-undo2 scans did not settle", flush=True)
        return
    ok5 = check("toggle again -> whole doc", store.total_pages(), base_pages)

    got_blocks = [s.document().blockCount() for s in store.segments]
    ok6 = check("per-segment blocks restored", got_blocks, base_blocks)

    window.close()
    if all((ok1, ok2, ok3, ok4, ok5, ok6)):
        print("WORD-FLOW PROBE OK", flush=True)
    else:
        print("PROBE BROKEN", flush=True)


if __name__ == "__main__":
    main()
