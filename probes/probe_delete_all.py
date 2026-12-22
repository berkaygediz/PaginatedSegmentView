# probe_delete_all.py - gate: Ctrl+A + Backspace deletes the WHOLE

import bisect
import sys
import time

import paginated_document_view as pdv
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 75_000  # 3 segments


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


def main():
    _app = QApplication(sys.argv)
    print(
        f"=== probe · Ctrl+A + Backspace deletes ALL · {BLOCKS:,} blocks ===",
        flush=True,
    )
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

    # (fresh document): single-segment delete must fall through
    cursor = seg0.textCursor()
    cursor.select(QTextCursor.SelectionType.WordUnderCursor)
    word_len = len(cursor.selectedText())
    seg0.setTextCursor(cursor)
    others_before = [s.document().characterCount() for s in store.segments[1:]]
    before = seg0.document().characterCount()
    QTest.keyClick(seg0, Qt.Key.Key_Backspace)
    QApplication.processEvents()
    after = seg0.document().characterCount()
    others_ok = all(
        s.document().characterCount() == n
        for s, n in zip(store.segments[1:], others_before)
    )
    ok4 = (before - after) == word_len and others_ok
    print(
        f"{'PASS' if ok4 else 'FAIL'}  single-segment delete falls through: "
        f"removed {before - after}/{word_len} chars · others untouched: {others_ok}",
        flush=True,
    )

    # Ctrl+A everywhere
    QTest.keyClick(seg0, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    holders = [s for s in store.segments if s.textCursor().hasSelection()]
    ok1 = len(holders) == len(store.segments)
    print(
        f"{'PASS' if ok1 else 'FAIL'}  Ctrl+A selected in {len(holders)}/{len(store.segments)} segments",
        flush=True,
    )

    # Backspace empties everything
    QTest.keyClick(seg0, Qt.Key.Key_Backspace)
    QApplication.processEvents()
    counts = [s.document().blockCount() for s in store.segments]
    chars = [s.document().characterCount() for s in store.segments]
    ok2 = all(c == 1 and ch <= 1 for c, ch in zip(counts, chars))
    print(
        f"{'PASS' if ok2 else 'FAIL'}  every segment empty: blockCounts={counts} chars={chars}",
        flush=True,
    )

    # page counts republish (BEFORE undo diagnostics - undo changes
    # content again and would republish pages a second time)
    if not settle(window):
        print("PROBE BROKEN: post-delete scans did not settle", flush=True)
        return
    total = store.total_pages()
    ok3 = total == len(store.segments)
    print(
        f"{'PASS' if ok3 else 'FAIL'}  pages republished: total={total} (segments={len(store.segments)})",
        flush=True,
    )

    # G2b diagnostics: WHICH link is broken?
    doc0 = seg0.document()
    undo_enabled = doc0.isUndoRedoEnabled()
    undo_avail = doc0.isUndoAvailable()
    print(
        f"  diag: undoRedoEnabled={undo_enabled} · undoAvailable={undo_avail}",
        flush=True,
    )

    # D1: fresh golden engine, NOT read-only: does the delete get recorded?
    probe_doc = pdv.PaginatedDocumentView()
    probe_doc.setReadOnly(False)
    super(pdv.PaginatedDocumentView, probe_doc).setHtml(
        "<p>alpha beta gamma delta</p><p>epsilon zeta</p>"
    )
    QApplication.processEvents()
    c = QTextCursor(probe_doc.document())
    c.setPosition(6)
    c.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
    c.removeSelectedText()
    QApplication.processEvents()
    d1_avail = probe_doc.document().isUndoAvailable()
    print(
        f"  diag D1 fresh-engine delete recorded: undoAvailable={d1_avail}", flush=True
    )

    # D2: same engine, AFTER a read-only round trip (activate cycle shape)
    probe_doc.setReadOnly(True)
    QApplication.processEvents()
    probe_doc.setReadOnly(False)
    QApplication.processEvents()
    d2_avail = probe_doc.document().isUndoAvailable()
    print(f"  diag D2 after read-only round-trip: undoAvailable={d2_avail}", flush=True)
    probe_doc.deleteLater()

    # D0: root cause on PLAIN Qt widgets (our classes OUT of the picture)
    from PySide6.QtWidgets import QTextBrowser, QTextEdit

    b = QTextBrowser()
    b.setReadOnly(False)
    b.setHtml("<p>alpha beta</p>")
    cb = QTextCursor(b.document())
    cb.setPosition(1)
    cb.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
    cb.removeSelectedText()
    d0a = b.document().isUndoAvailable()
    b.document().setUndoRedoEnabled(True)
    cb = QTextCursor(b.document())
    cb.setPosition(0)
    cb.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
    cb.removeSelectedText()
    d0c = b.document().isUndoAvailable()

    e = QTextEdit()
    e.setHtml("<p>alpha beta</p>")
    ce = QTextCursor(e.document())
    ce.setPosition(1)
    ce.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
    ce.removeSelectedText()
    d0b = e.document().isUndoAvailable()

    print(
        f"  diag D0 plain QTextBrowser undoAvailable={d0a}"
        f" · after setUndoRedoEnabled(True)={d0c}"
        f" · plain QTextEdit={d0b}",
        flush=True,
    )
    b.deleteLater()
    e.deleteLater()

    doc0.undo()  # DIRECT undo: bypasses key/shortcut/proxy machinery
    QApplication.processEvents()
    direct_chars = doc0.characterCount()
    print(f"  diag: direct doc.undo() -> chars={direct_chars:,}", flush=True)

    if direct_chars > 1:
        doc0.redo()  # re-delete: give the KEY path something to undo
        QApplication.processEvents()
        QTest.keyClick(seg0, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        QApplication.processEvents()
        key_chars = doc0.characterCount()
        print(f"  diag: key Ctrl+Z -> chars={key_chars:,}", flush=True)
        ok_undo = key_chars > 1
    else:
        ok_undo = False

    print(
        f"{'PASS' if ok_undo else 'FAIL'}  G2b Ctrl+Z restores active segment "
        f"(enabled={undo_enabled} · avail={undo_avail} · direct={direct_chars:,})",
        flush=True,
    )

    window.close()
    if ok1 and ok2 and ok3 and ok4 and ok_undo:
        print("PROBE OK", flush=True)
    else:
        print("PROBE BROKEN", flush=True)


if __name__ == "__main__":
    main()
