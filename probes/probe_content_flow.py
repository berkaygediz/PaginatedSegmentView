# probe_content_flow.py - gate: draining ONE segment pulls content

import sys
import time

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 100_000  # 5 segments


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


def drain(window, seg):
    """Select ALL of seg's content and delete it through the golden
    editor path (single-segment selection falls through -- the normal
    delete). Returns True if drained."""
    doc = seg.document()
    c = QTextCursor(doc)
    c.select(QTextCursor.SelectionType.Document)
    seg.setTextCursor(c)
    before = doc.characterCount()
    QTest.keyClick(seg, Qt.Key.Key_Backspace)
    QApplication.processEvents()
    return doc.blockCount() <= 1 and before > 1000


def main():
    _app = QApplication(sys.argv)
    print(f"=== content-flow probe · {BLOCKS:,} blocks ===", flush=True)
    store = SegmentStore(build_html(BLOCKS))
    window = SegmentedWindow(store)
    window.resize(1100, 850)
    window.show()
    QApplication.processEvents()
    if not settle(window):
        print("PROBE BROKEN: scans did not settle", flush=True)
        return
    blocks_before = [s.document().blockCount() for s in store.segments]
    total_before = sum(blocks_before)
    print(f"baseline blocks: {blocks_before} (total {total_before:,})", flush=True)

    # drain segment 1 (middle) - segment 0 is the ACTIVE one
    seg1 = store.segments[1]
    # activate seg1 first (single-segment selection path)
    doc = seg1.document()
    cursor = QTextCursor(doc)
    cursor.setPosition(doc.characterCount() // 2)
    seg1.setTextCursor(cursor)
    base = store.first_page_of(seg1)
    rect = doc.documentLayout().blockBoundingRect(cursor.block())
    import bisect

    j = bisect.bisect_right(seg1._page_breaks, rect.y()) - 1
    j = max(0, min(j, seg1.get_page_count() - 1))
    window.activate_page(base + j)
    window.scroll_to_page(base + j)
    QApplication.processEvents()
    seg1.setFocus()
    QApplication.processEvents()
    cr = seg1.cursorRect().center()
    QTest.mouseClick(
        seg1,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(max(1, cr.x()), max(1, cr.y())),
    )
    QApplication.processEvents()

    donor_head = store.segments[2].document().findBlockByNumber(0).text()
    ok_d = drain(window, seg1)
    if not ok_d:
        print("PROBE BROKEN: drain failed", flush=True)
        return
    print("segment 1 drained", flush=True)

    # wait for the flow timer + scans to finish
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
        print("PROBE BROKEN: post-flow scans did not settle", flush=True)
        return

    blocks_after = [s.document().blockCount() for s in store.segments]
    total_after = sum(blocks_after)
    print(f"after-flow blocks: {blocks_after} (total {total_after:,})", flush=True)

    f1 = blocks_after[1] >= 20000  # refilled from the donor
    print(
        f"{'PASS' if f1 else 'FAIL'}  F1 drained segment refilled: "
        f"{blocks_after[1]:,} blocks",
        flush=True,
    )

    deleted = blocks_before[1] - 1  # segment 1's original content minus empty root
    f2 = (total_before - total_after) <= deleted + 10  # conservation (+slack)
    print(
        f"{'PASS' if f2 else 'FAIL'}  F2 block conservation: "
        f"lost {total_before - total_after:,} <= deleted {deleted:,} (+slack)",
        flush=True,
    )

    # 25001 blocks deleted (~757 pages): expect ~2275, NOT the original
    # 3033 (v1 gate was impossible by design)
    f3 = 2200 <= store.total_pages() <= 2350
    print(
        f"{'PASS' if f3 else 'FAIL'}  F3 pages republished: {store.total_pages():,} (expect ~2275)",
        flush=True,
    )

    # F5: the natural 1-block tail must NEVER be touched (v1 cascade bug)
    f5 = store.segments[-1].document().blockCount() <= 1
    print(
        f"{'PASS' if f5 else 'FAIL'}  F5 natural tail untouched: "
        f"{store.segments[-1].document().blockCount()} blocks",
        flush=True,
    )

    # F4: seg1 now CONTAINS the donor's former head text
    seg1_text = store.segments[1].document().findBlockByNumber(0).text()
    f4 = donor_head.strip() in seg1_text or seg1_text.strip() == donor_head.strip()
    print(
        f"{'PASS' if f4 else 'FAIL'}  F4 content flowed: donor head "
        f"{'IS' if f4 else 'is NOT'} now segment 1's head",
        flush=True,
    )

    window.close()
    if f1 and f2 and f3 and f4 and f5:
        print("CONTENT FLOW PROBE OK", flush=True)
    else:
        print("PROBE BROKEN", flush=True)


if __name__ == "__main__":
    main()
