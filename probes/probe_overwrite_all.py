# probe_overwrite_all.py - Ctrl+A + TYPING replaces the WHOLE

import bisect
import sys
import time

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 75_000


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
    print(f"=== overwrite probe · {BLOCKS:,} blocks ===", flush=True)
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
    base_pages = store.total_pages()
    base_blocks = [s.document().blockCount() for s in store.segments]

    # Ctrl+A + type "x" -> the WHOLE document becomes "x", ONE page
    QTest.keyClick(seg0, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    QTest.keyClicks(seg0, "x")
    QApplication.processEvents()
    if not settle(window):
        print("PROBE BROKEN: post-overwrite settle", flush=True)
        return
    ok_a = check("G8a overwrite -> ONE page", store.total_pages(), 1)
    ok_a2 = check("G8a segments collapsed", len(store.segments), 1)
    text = store.segments[0].toPlainText().replace("\u2029", "\n").strip()
    ok_b = check("G8b content == typed text", text, "x")

    # ONE Ctrl+Z -> whole document back
    QTest.keyClick(store.segments[0], Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    if not settle(window):
        print("PROBE BROKEN: post-undo settle", flush=True)
        return
    ok_c = check("G8c ONE Ctrl+Z -> whole doc", store.total_pages(), base_pages)
    ok_c2 = check("G8c segments restored", len(store.segments), 4)

    # Ctrl+Y -> one page again
    QTest.keyClick(store.segments[0], Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    if not settle(window):
        print("PROBE BROKEN: post-redo settle", flush=True)
        return
    ok_d = check("G8d Ctrl+Y -> one page again", store.total_pages(), 1)

    # restore again, then type + Ctrl+Z: only the typing undoes
    QTest.keyClick(store.segments[0], Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    if not settle(window):
        print("PROBE BROKEN: post-undo2 settle", flush=True)
        return
    seg = store.segments[0]
    activate_mid(window, seg)
    QTest.keyClicks(seg, "q")
    QApplication.processEvents()
    if not settle(window):
        print("PROBE BROKEN: post-type settle", flush=True)
        return
    QTest.keyClick(seg, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    if not settle(window):
        print("PROBE BROKEN: post-undo3 settle", flush=True)
        return
    ok_e = check("G8e type+Ctrl+Z -> doc intact", store.total_pages(), base_pages)
    ok_e2 = check(
        "G8e blocks intact",
        [s.document().blockCount() for s in store.segments],
        base_blocks,
    )

    window.close()
    if all((ok_a, ok_a2, ok_b, ok_c, ok_c2, ok_d, ok_e, ok_e2)):
        print("OVERWRITE PROBE OK", flush=True)
    else:
        print("PROBE BROKEN", flush=True)


if __name__ == "__main__":
    main()
