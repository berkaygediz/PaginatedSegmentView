# probe_segment_typing.py - GATE: typing cost in the segmented

import bisect
import random
import sys
import time

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from paginated_segment_view import (
    SegmentedWindow,
    SegmentStore,
)

BLOCKS = 200_000
SENTENCE = "yavas yazmak baska bir seydir"
MIN_DELAY_MS = 150
MAX_DELAY_MS = 300


def build_html(blocks):
    return "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(blocks)
    )


def settle(window, seconds=180.0):
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        QApplication.processEvents()
        pending = any(
            getattr(seg, "_scan_dirty", False)
            or getattr(seg, "_scan_state", None) is not None
            for seg in window.store.segments
        )
        if pending:
            time.sleep(0.02)
        else:
            return


def instrument_paint(view):
    stats = {"count": 0, "total_ms": 0.0}
    original = view.paintEvent

    def timed_paint(event):
        started = time.perf_counter()
        original(event)
        stats["count"] += 1
        stats["total_ms"] += (time.perf_counter() - started) * 1000.0

    view.paintEvent = timed_paint
    return stats


def place_caret(seg, window, where):
    """Caret to the middle (or end) of the segment; scrolls the global
    view so its page is visible; activates the segment's editor."""
    doc = seg.document()
    cursor = QTextCursor(doc)
    if where == "middle":
        cursor.setPosition(doc.characterCount() // 2)
    else:
        cursor.movePosition(QTextCursor.MoveOperation.End)
    seg.setTextCursor(cursor)
    base = window.store.first_page_of(seg)
    rect = doc.documentLayout().blockBoundingRect(cursor.block())
    j = bisect.bisect_right(seg._page_breaks, rect.y()) - 1
    j = max(0, min(j, seg.get_page_count() - 1))
    window.activate_page(base + j)
    window.scroll_to_page(base + j)
    QApplication.processEvents()


def type_burst(seg, rng):
    seg.setFocus()
    QApplication.processEvents()
    # Real input path: a mouse click at the caret.
    cr = seg.cursorRect().center()
    QTest.mouseClick(
        seg,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(max(1, cr.x()), max(1, cr.y())),
    )
    QApplication.processEvents()
    char_before = seg.document().characterCount()
    samples = []
    for ch in SENTENCE:
        started = time.perf_counter()
        QTest.keyClicks(seg, ch)
        QApplication.processEvents()
        samples.append((time.perf_counter() - started) * 1000.0)
        QTest.qWait(rng.randint(MIN_DELAY_MS, MAX_DELAY_MS))
    inserted = seg.document().characterCount() - char_before
    samples.sort()
    return (
        inserted,
        sum(samples) / len(samples),
        samples[int(len(samples) * 0.95)],
    )


def verdict(avg):
    if avg < 20:
        return "EXCELLENT (<20ms paper-like)"
    if avg < 60:
        return "OK (20-60ms slightly perceptible)"
    if avg < 100:
        return "SLOW (>60ms annoying)"
    return "BAD (>100ms user cools off)"


def main():
    _app = QApplication(sys.argv)
    print(f"=== typing probe · {BLOCKS:,} blocks, segmented ===", flush=True)
    print("monolithic reference: middle ~71 ms · end ~14 ms", flush=True)

    t0 = time.perf_counter()
    store = SegmentStore(build_html(BLOCKS))
    build_ms = (time.perf_counter() - t0) * 1000.0
    print(
        f"store built: {len(store.segments)} segments in {build_ms:.0f} ms", flush=True
    )

    window = SegmentedWindow(store)
    window.resize(1100, 850)
    window.show()
    QApplication.processEvents()
    t0 = time.perf_counter()
    settle(window)
    print(
        f"scans settled in {(time.perf_counter() - t0) * 1000.0:.0f} ms"
        f" · pages={store.total_pages():,}",
        flush=True,
    )

    seg = store.segments[len(store.segments) // 2]
    stats = instrument_paint(seg)
    for where in ("middle", "end"):
        place_caret(seg, window, where)
        inserted, avg, p95 = type_burst(seg, random.Random(42))
        if inserted < len(SENTENCE):
            print(
                f"  {where:6s}: PROBE BROKEN -- inserted {inserted}/{len(SENTENCE)}",
                flush=True,
            )
            continue
        paint_per_key = stats["total_ms"] / max(1, len(SENTENCE))
        print(
            f"  {where:6s}: key avg {avg:6.2f} ms · p95 {p95:6.2f} ms"
            f" · paint/key {paint_per_key:5.2f} ms"
            f" · other/key {avg - paint_per_key:6.2f} ms"
            f" · {verdict(avg)}",
            flush=True,
        )
    window.close()
    print("PROBE OK", flush=True)


if __name__ == "__main__":
    main()
