# probe_protect_cycle.py - the field chain that blocked typing:

import bisect
import sys
import time

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 100_000  # 4 segments x 25,000 - small enough for a fast cycle


def build_html(blocks):
    return "".join(
        f"<p>protect probe paragraph {i} with plain running text</p>"
        for i in range(blocks)
    )


def settle(window, seconds=60.0):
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


def check(label, got, want):
    ok = got == want
    print(f"{'PASS' if ok else 'FAIL'}  {label}: got={got} want={want}", flush=True)
    return ok


def click_segment(window, seg):
    """Field-equivalent click: caret mid-document + real mouse click on
    the editor (the app's activation entry)."""
    doc = seg.document()
    cursor = QTextCursor(doc)
    cursor.setPosition(doc.characterCount() // 2)
    seg.setTextCursor(cursor)
    base = window.store.first_page_of(seg)
    rect = doc.documentLayout().blockBoundingRect(cursor.block())
    j = bisect.bisect_right(seg._page_breaks, rect.y()) - 1
    j = max(0, min(j, seg.get_page_count() - 1))
    window.activate_page(base + j)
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


def force_active(window):
    window.activateWindow()
    QApplication.setActiveWindow(window)
    QApplication.processEvents()


def type_text(seg, text):
    QTest.keyClicks(seg, text)
    QApplication.processEvents()


def main():
    _app = QApplication(sys.argv)
    store, _stats = SegmentStore.from_html_streaming(build_html(BLOCKS))
    window = SegmentedWindow(store, cold_window=True)
    window.resize(1100, 850)
    window.show()
    QApplication.processEvents()
    settle(window)
    print("=== P · protect-cycle contract ===", flush=True)
    segs = store.segments
    results = []
    results.append(check("baseline segments", len(segs), 4))
    mid = segs[3]
    first = segs[0]

    # Field order: protection ON before ANY segment activation.
    window.set_protected(True)
    results.append(check("protect ON with no active seg", window._protected, True))

    # ... then OFF, still no activation.
    window.set_protected(False)
    results.append(check("protect OFF no-activation", window._protected, False))

    # The user's blocked point: click a page AFTER the cycle.
    click_segment(window, mid)
    results.append(
        check("seg 3 writable after cycle", mid.isReadOnly(), False)
    )

    before = mid.toPlainText()
    type_text(mid, "X")
    results.append(check("typing inserts", mid.toPlainText() != before, True))

    # Standard chain: protect ON while active -> locked.
    window.set_protected(True)
    results.append(
        check("protect ON locks ACTIVE seg", mid.isReadOnly(), True)
    )
    # Move segment while protected: new activation honors protect.
    click_segment(window, first)
    results.append(
        check("other seg locked while protected", first.isReadOnly(), True)
    )
    # Protect OFF AT THAT segment: immediate unlock.
    window.set_protected(False)
    results.append(
        check("protect OFF unlocks current", first.isReadOnly(), False)
    )
    # Back to seg 3: activation must unlock (heal parity).
    click_segment(window, mid)
    force_active(window)
    print(
        f"  post-force telemetry: mid.hasFocus={mid.hasFocus()}"
        f" owner={QApplication.focusWidget()!r}",
        flush=True,
    )
    results.append(
        check("back to seg 3 writable", mid.isReadOnly(), False)
    )
    window.eventFilter_spy = window.eventFilter

    def spy(obj, event):
        if event.type() == event.Type.KeyPress:
            print(
                f"[spy] KeyPress key={event.key()} text={event.text()!r}",
                flush=True,
            )
        r = window.eventFilter_spy(obj, event)
        if event.type() == event.Type.KeyPress:
            print(f"[spy] -> filter return {r}", flush=True)
        return r

    window.eventFilter = spy
    before_y = mid.toPlainText()
    table = mid.textCursor()
    table.setPosition(len(before_y))
    mid.setTextCursor(table)
    table.insertText("D")
    did_insert = mid.toPlainText() != before_y
    results.append(check("direct cursor insert", did_insert, True))
    before_y = mid.toPlainText()
    kp_hits: list = []

    orig_kp = mid.keyPressEvent

    def kp_watch(event, *a, **kw):
        kp_hits.append((int(event.key()), event.text()))
        try:
            print(
                "  [gate-telemetry]",
                f"h={mid.document().size().height():.0f}",
                f"chars={mid.document().characterCount():,}",
                f"limit={getattr(mid, '_layout_height_limit', None)!r}",
                f"hit={getattr(mid, '_layout_limit_hit', None)!r}",
                f"cursor_pos={mid.textCursor().position():,}",
                f"ro={mid.isReadOnly()!r}",
            )
        except Exception as exc:  # noqa: BLE001
            print(f"  [gate-telemetry error] {exc!r}")
        return orig_kp(event, *a, **kw)

    mid.keyPressEvent = kp_watch
    type_text(mid, "Y")
    print(
        f"TRACE P7b keyPress calls: {kp_hits}",
        flush=True,
    )
    print(
        f"  focus telemetry: mid.hasFocus={mid.hasFocus()}"
        f" owner={QApplication.focusWidget()!r}"
        f" protected={window._protected}",
        flush=True,
    )
    mid.setFocus()
    QApplication.processEvents()
    print(
        f"  after explicit setFocus: mid.hasFocus={mid.hasFocus()}"
        f" owner={QApplication.focusWidget()!r}",
        flush=True,
    )
    type_text(mid, "Y")
    results.append(check("typing again", mid.toPlainText(), before_y + "Y"))

    window.close()
    QApplication.processEvents()
    total_ok = all(results)
    print(f"finalize P: total results {sum(results)}/{len(results)}", flush=True)
    if total_ok:
        print("PROTECT-CYCLE PROBE OK", flush=True)
        sys.exit(0)
    print("PROBE BROKEN -- protect-cycle contract violated", flush=True)
    sys.exit(1)


if __name__ == "__main__":
    main()
