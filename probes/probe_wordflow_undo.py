# probe_wordflow_undo.py - gate: Ctrl+Z after a single-segment

import bisect
import sys
import time

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 100_000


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
    _app = QApplication(sys.argv)
    print(f"=== wordflow-undo gate · {BLOCKS:,} blocks ===", flush=True)
    store = SegmentStore(build_html(BLOCKS))
    window = SegmentedWindow(store)
    window.resize(1100, 850)
    window.show()
    QApplication.processEvents()
    if not settle(window):
        print("PROBE BROKEN: scans did not settle", flush=True)
        return
    blocks_base = [s.document().blockCount() for s in store.segments]
    total_base = sum(blocks_base)
    print(f"baseline blocks: {blocks_base} (total {total_base:,})", flush=True)

    seg1 = store.segments[1]
    donor = store.segments[2]
    donor_head_before = donor.document().findBlockByNumber(0).text()
    activate_mid(window, seg1)

    # Drain seg1 through the editor and let the content flow run
    doc = seg1.document()
    c = QTextCursor(doc)
    c.select(QTextCursor.SelectionType.Document)
    seg1.setTextCursor(c)
    QTest.keyClick(seg1, Qt.Key.Key_Backspace)
    QApplication.processEvents()
    deadline = time.perf_counter() + 120.0
    while time.perf_counter() < deadline:
        QApplication.processEvents()
        time.sleep(0.02)
        if window._flow_state is None and not any(
            getattr(s, "_scan_dirty", False)
            or getattr(s, "_scan_state", None) is not None
            for s in window.store.segments
        ):
            break
    if not settle(window):
        print("PROBE BROKEN: post-flow settle", flush=True)
        return
    blocks_flow = [s.document().blockCount() for s in store.segments]
    print(f"after flow: blocks={blocks_flow}", flush=True)
    if blocks_flow[1] < 20000:
        print("PROBE BROKEN: flow did not refill", flush=True)
        return

    # W2: Ctrl+Z until the target's undo stack is empty
    undos = 0
    while seg1.document().isUndoAvailable():
        QTest.keyClick(seg1, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        QApplication.processEvents()
        undos += 1
        if undos > 50:
            break
    blocks_final = [s.document().blockCount() for s in store.segments]
    total_final = sum(blocks_final)
    print(f"W2 after {undos} Ctrl+Z: blocks={blocks_final}", flush=True)

    # W3: conservation. Correct semantics: the flow is engine
    want_total = total_base
    loss = want_total - total_final
    print(
        f"W3 conservation: total {total_final:,} (want {want_total:,})"
        f" -> LOSS {loss:,} blocks",
        flush=True,
    )

    # W4: the donor's transferred blocks must be back at its head
    donor_head_after = donor.document().findBlockByNumber(0).text()
    head_back = donor_head_after == donor_head_before
    print(f"W4 donor head back: {head_back}", flush=True)

    ok = loss == 0 and head_back and undos == 1
    print(
        f"{'PASS' if ok else 'RED'}  wordflow undo conservation"
        f" {'intact' if ok else f'-- loss {loss:,} blocks / {undos} undos'}",
        flush=True,
    )
    window.close()
    if ok:
        print("WORDFLOW-UNDO PROBE OK", flush=True)
    else:
        print("WORDFLOW-UNDO PROBE RED", flush=True)


if __name__ == "__main__":
    main()
