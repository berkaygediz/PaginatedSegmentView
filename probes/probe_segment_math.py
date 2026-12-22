# probe_segment_math.py - does typing cost scale with document size?

import random
import sys
import time

from paginated_document_view import PaginatedDocumentView
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

SIZES = (10000, 25000, 50000, 100000, 200000)
SENTENCE = "yavas yazmak baska bir seydir"
MIN_DELAY_MS = 150
MAX_DELAY_MS = 300


def build_view(blocks):
    html = "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(blocks)
    )
    view = PaginatedDocumentView()
    view.resize(900, 700)
    view.setReadOnly(False)
    super(PaginatedDocumentView, view).setHtml(html)
    return view


def settle(view, seconds=180.0):
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        QApplication.processEvents()
        if (
            getattr(view, "_scan_dirty", False)
            or getattr(view, "_scan_state", None) is not None
        ):
            time.sleep(0.02)
        else:
            return


def measure(view, position):
    cursor = QTextCursor(view.document())
    if position == "middle":
        cursor.setPosition(view.document().characterCount() // 2)
    else:
        cursor.movePosition(QTextCursor.MoveOperation.End)
    view.setTextCursor(cursor)
    rect = view.document().documentLayout().blockBoundingRect(cursor.block())
    step = view.page_height + view.page_spacing
    view.set_virtual_y(max(0.0, (int(rect.y() // step) - 1) * step))
    view.setFocus()
    QApplication.processEvents()

    char_before = view.document().characterCount()
    samples = []
    rng = random.Random(42)
    for ch in SENTENCE:
        started = time.perf_counter()
        QTest.keyClicks(view, ch)
        QApplication.processEvents()
        samples.append((time.perf_counter() - started) * 1000.0)
        QTest.qWait(rng.randint(MIN_DELAY_MS, MAX_DELAY_MS))
    inserted = view.document().characterCount() - char_before
    if inserted < len(SENTENCE):
        return None
    samples.sort()
    return sum(samples) / len(samples), samples[int(len(samples) * 0.95)]


def main():
    _app = QApplication(sys.argv)
    print("=== segment math: mid-edit cost vs document size ===", flush=True)
    print("position  blocks      key avg      p95", flush=True)
    for blocks in SIZES:
        view = build_view(blocks)
        view.show()
        QApplication.processEvents()
        settle(view)
        for position in ("middle", "end"):
            result = measure(view, position)
            if result is None:
                print(f"{position:8s} {blocks:9,d}  PROBE BROKEN", flush=True)
                continue
            avg, p95 = result
            print(
                f"{position:8s} {blocks:9,d}  {avg:8.2f} ms  {p95:7.2f} ms", flush=True
            )
        view.exit_draft_mode()
        settle(view)
        view.close()
        QApplication.processEvents()
    print("PROBE OK", flush=True)


if __name__ == "__main__":
    main()
