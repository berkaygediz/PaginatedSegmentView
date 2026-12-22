# probe_cold_select_all.py - Word contract on a COLD-heavy document:

import bisect
import sys
import time

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 300_000  # 12 segments x 25,000 - the demo field shape
NEEDLE = "filler paragraph 99999 with plain running text"


def build_html(blocks):
    return "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(blocks)
    )


def settle(window, seconds=120.0):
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


def dump(window, tag):
    states = []
    for i, s in enumerate(window.store.segments):
        cold = window.store.is_cold(s)
        states.append(f"{i}:{'COLD' if cold else 'warm'}:b{s.document().blockCount():,}")
    print(
        f"  [{tag}] pages={window.store.total_pages():,}"
        f" segs={len(window.store.segments)} :: {', '.join(states[:8])}"
        + (
            f" +{len(window.store.segments) - 8} more"
            if len(window.store.segments) > 8
            else ""
        ),
        flush=True,
    )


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


def scenario(tag):
    store, stats = SegmentStore.from_html_streaming(build_html(BLOCKS))
    window = SegmentedWindow(store, cold_window=True)
    window.resize(1100, 850)
    window.show()
    QApplication.processEvents()
    results = []
    settle(window)
    print(f"=== {tag} · {BLOCKS:,} blocks ===", flush=True)
    segs = store.segments
    results.append(check(f"{tag}0 baseline segments", len(segs), 12))
    base_pages = store.total_pages()
    colds = sum(store.is_cold(s) for s in segs)
    print(
        f"  baseline: pages={base_pages:,} colds={colds}/12"
        f" · wall {stats['wall_s']:.1f} s",
        flush=True,
    )

    mid = segs[3]
    activate_mid(window, mid)
    settle(window)
    print(
        f"  active: seg 3 · base page={store.first_page_of(mid) + 1:,}"
        f" · tail={mid.toPlainText().split(chr(10))[-1]}",
        flush=True,
    )
    results.append(check(f"{tag}0b needle label is 99999", mid.toPlainText().split("\n")[-1], NEEDLE))
    results.append(
        check(
            f"{tag}0c baseline pages preserved",
            store.total_pages(),
            base_pages,
        )
    )
    return window, store, mid, base_pages, results


def run_gesture(window, store, mid, base_pages, tag, results):
    QTest.keyClick(mid, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    QTest.keyClick(mid, Qt.Key.Key_Delete)
    QApplication.processEvents()
    settle(window)
    dump(window, f"{tag} after delete+settle")
    results.append(check(f"{tag}1 Ctrl+A+Del collapses to ONE page", store.total_pages(), 1))
    QApplication.processEvents()

    QTest.keyClick(mid, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    settle(window)
    dump(window, f"{tag} after undo+settle")
    ok2 = check(f"{tag}2 one Ctrl+Z restores ALL pages", store.total_pages(), base_pages)
    results.append(ok2)

    presses = 1
    stable = store.total_pages()
    for presses in range(2, 26):
        QTest.keyClick(mid, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        QApplication.processEvents()
        settle(window)
        now = store.total_pages()
        if now == stable:
            break
        stable = now
        print(f"  [{tag} undo walk] press {presses}: pages={now:,}", flush=True)
    results.append(
        check(f"{tag}3 undo walk stable (presses={presses}) at baseline", stable, base_pages)
    )

    tail = mid.toPlainText().split("\n")[-1] if mid in window.store.segments else None
    results.append(
        check(f"{tag}4 active tail text ends at label 99999", str(tail), NEEDLE)
    )


def main():
    _app = QApplication(sys.argv)
    # One window per process (the sibling-probe convention): a teardown
    args = sys.argv[1:]
    wanted = []
    i = 0
    while i < len(args):
        if args[i] in ("--scenario", "-s") and i + 1 < len(args):
            wanted.append(args[i + 1])
            i += 2
        elif args[i].upper() in ("A", "B"):
            wanted.append(args[i])
            i += 1
        else:
            i += 1
    wanted = wanted or ["A", "B"]
    plans = [w.upper()[0] for w in wanted]
    total_ok = True
    for tag in plans:
        warm_others = tag == "B"
        results = []
        window = store = mid = None
        base_pages = None
        try:
            window, store, mid, base_pages, results = scenario(tag)
            if warm_others:
                # the field state: early cool cooled everything but the
                # active segment (no undo pins -> cool is allowed).
                for s in store.segments:
                    if s is not mid:
                        store.cool(s)
                QApplication.processEvents()
                colds = sum(store.is_cold(s) for s in store.segments)
                print(f"  cools: {colds}/12 cold, pages={store.total_pages():,}", flush=True)
                results.append(
                    check(
                        f"{tag}0d only the active segment stays warm",
                        colds,
                        11,
                    )
                )
            run_gesture(window, store, mid, base_pages, tag, results)
        finally:
            if window is not None:
                window.close()
                QApplication.processEvents()
        total_ok = total_ok and all(results)
        print(f"finalize {tag}: total results {sum(results)}/{len(results)}", flush=True) if results else None

    if total_ok:
        print("COLD-SELECT PROBE OK", flush=True)
        sys.exit(0)
    else:
        print("PROBE BROKEN -- cold-select contract violated", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
