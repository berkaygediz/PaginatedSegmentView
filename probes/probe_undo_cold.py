# probe_undo_cold.py - gate: whole-document delete + undo must

import bisect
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


def settle(segs, timeout=180.0):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        QApplication.processEvents()
        if all(
            not getattr(s, "_scan_dirty", False)
            and getattr(s, "_scan_state", None) is None
            for s in segs
        ):
            return True
        time.sleep(0.02)
    return False


def spin(ms):
    end = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < end:
        QApplication.processEvents()
        time.sleep(0.01)


def wait_rebalance(window, timeout=60.0):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        QApplication.processEvents()
        warm_busy = bool(window._warm_queue) or (
            getattr(window, "_warm_timer", None) is not None
            and window._warm_timer.isActive()
        )
        if not warm_busy:
            time.sleep(0.1)
            QApplication.processEvents()
            return True
        time.sleep(0.02)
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
    print(f"=== undo-cold probe · {BLOCKS:,} blocks ===", flush=True)
    store = SegmentStore(build_html(BLOCKS))
    window = SegmentedWindow(store, cold_window=True)
    window.resize(1100, 850)
    window.show()
    QApplication.processEvents()
    if not settle(store.segments):
        print("PROBE BROKEN: scans did not settle", flush=True)
        return
    base_blocks = [s.document().blockCount() for s in store.segments]
    base_pages = store.total_pages()
    print(f"baseline: pages={base_pages:,} blocks={base_blocks}", flush=True)

    seg0 = store.segments[0]
    activate_mid(window, seg0)
    # FIELD scenario: distant segments cooled BEFORE the delete
    # (the probe gap - all-warm-at-delete never exercised this)
    spin(800)  # rebalance at the head cools seg2..seg4
    cold_before = sum(1 for s in store.segments if store.is_cold(s))
    print(f"  cold before delete: {cold_before}/{len(store.segments)}", flush=True)

    # type, then whole-document delete, then LET THE COLD WINDOW
    # rebalance (this is where v1 lost the undo stacks)
    QTest.keyClicks(seg0, "hello")
    QApplication.processEvents()
    QTest.keyClick(seg0, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    QTest.keyClick(seg0, Qt.Key.Key_Backspace)
    QApplication.processEvents()
    spin(1200)  # debounce + rebalance fires HERE
    wait_rebalance(window)
    if not settle([s for s in store.segments if not store.is_cold(s)]):
        print("PROBE BROKEN: post-delete settle", flush=True)
        return
    deleted_pages = store.total_pages()
    print(f"deleted: pages={deleted_pages:,} (expect 1)", flush=True)

    # one Ctrl+Z restores EVERYTHING
    QTest.keyClick(store.segments[0], Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    deadline = time.perf_counter() + 30.0
    while time.perf_counter() < deadline:
        QApplication.processEvents()
        if not window._restore_state and not window._warm_queue:
            break
        time.sleep(0.02)
    if not settle([s for s in store.segments if not store.is_cold(s)]):
        print("PROBE BROKEN: post-undo settle", flush=True)
        return
    # A restored cold segment carries its content in the
    got_blocks = [
        store._cold[id(s)]["blocks"] if store.is_cold(s) else s.document().blockCount()
        for s in store.segments
    ]
    got_pages = store.total_pages()
    ok_u2 = got_blocks == base_blocks
    ok_u3 = got_pages == base_pages
    print(
        f"{'PASS' if ok_u2 else 'FAIL'}  every segment restored"
        f" (cold=cache): {got_blocks} (want {base_blocks})",
        flush=True,
    )
    print(
        f"{'PASS' if ok_u3 else 'FAIL'}  pages restored: {got_pages:,}"
        f" (want {base_pages:,})",
        flush=True,
    )

    # RAM-flat restore: the warm count after the
    warm_after = sum(1 for s in store.segments if not store.is_cold(s))
    warm_before = len(store.segments) - cold_before
    ok_flat = warm_after == warm_before
    print(
        f"{'PASS' if ok_flat else 'FAIL'}  RAM-flat restore: warm {warm_after}"
        f" == before-delete {warm_before}",
        flush=True,
    )

    # visit semantics - warming ONE restored-cold segment brings
    # the pre-delete content back LIVE (the outcome, deferred).
    cold_restored = [s for s in store.segments if store.is_cold(s)]
    ok_visit = True
    if cold_restored:
        probe_seg = cold_restored[0]
        idx = store.segments.index(probe_seg)
        store.warm(probe_seg)
        if probe_seg.document().blockCount() != base_blocks[idx]:
            ok_visit = False
    print(
        f"{'PASS' if ok_visit else 'FAIL'}  visit warms cold content live",
        flush=True,
    )

    # Ctrl+Y back to one page
    QTest.keyClick(store.segments[0], Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    deadline = time.perf_counter() + 30.0
    while time.perf_counter() < deadline:
        QApplication.processEvents()
        if not window._restore_state and not window._warm_queue:
            break
        time.sleep(0.02)
    if not settle([s for s in store.segments if not store.is_cold(s)]):
        print("PROBE BROKEN: post-redo settle", flush=True)
        return
    ok_u4 = store.total_pages() == 1
    print(
        f"{'PASS' if ok_u4 else 'FAIL'}  Ctrl+Y -> one page: {store.total_pages():,}",
        flush=True,
    )

    window.close()
    if ok_u2 and ok_u3 and ok_u4 and ok_flat and ok_visit:
        print("UNDO-COLD PROBE OK", flush=True)
    else:
        print("PROBE BROKEN", flush=True)


if __name__ == "__main__":
    main()
