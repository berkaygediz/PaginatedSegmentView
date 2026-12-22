# probe_scroll_consistency.py - gate: scroll determinism.

import hashlib
import os
import sys
import time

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
            getattr(seg, "_scan_dirty", False)
            or getattr(seg, "_scan_state", None) is not None
            for seg in window.store.segments
        )
        if pending:
            time.sleep(0.02)
        else:
            return


def freeze_caret(window):
    """Stops the active segment's caret blink so snapshots are
    pixel-deterministic."""
    seg = getattr(window, "_active_seg", None)
    if seg is not None:
        seg.cursor_timer.stop()
        seg.cursor_visible = False
        seg.viewport().update()
        QApplication.processEvents()


def snapshot(window):
    image = window.grab().toImage()
    return hashlib.md5(image.constBits()).hexdigest(), image


def stepped_scroll(window, target, step_px=600):
    bar = window.verticalScrollBar()
    while abs(bar.value() - target) > step_px:
        nxt = bar.value() + (step_px if target > bar.value() else -step_px)
        bar.setValue(int(nxt))
        QApplication.processEvents()
    bar.setValue(int(target))
    QApplication.processEvents()
    time.sleep(0.05)
    QApplication.processEvents()


def main():
    _app = QApplication(sys.argv)
    print(f"=== scroll consistency probe · {BLOCKS:,} blocks ===", flush=True)
    store = SegmentStore(build_html(BLOCKS))
    window = SegmentedWindow(store)
    window.resize(1100, 850)
    window.show()
    QApplication.processEvents()
    settle(window)
    print(f"pages={store.total_pages():,}", flush=True)

    # Activate a middle segment: the overlay editor joins the test.
    middle = store.total_pages() // 2
    window.activate_page(middle)
    QApplication.processEvents()
    freeze_caret(window)

    bar = window.verticalScrollBar()
    v1 = int(bar.maximum() * 0.60)
    v2 = int(bar.maximum() * 0.20)

    stepped_scroll(window, v1)
    hash_v1_a, img_a = snapshot(window)
    stepped_scroll(window, v2)
    hash_v2, _ = snapshot(window)
    stepped_scroll(window, v1)
    hash_v1_b, img_b = snapshot(window)
    bar.setValue(v1)
    QApplication.processEvents()
    time.sleep(0.05)
    QApplication.processEvents()
    hash_v1_c, _ = snapshot(window)

    print(f"V1 stepped  : {hash_v1_a}", flush=True)
    print(f"V2          : {hash_v2}", flush=True)
    print(f"V1 returned : {hash_v1_b}", flush=True)
    print(f"V1 instant  : {hash_v1_c}", flush=True)

    ok = hash_v1_a == hash_v1_b == hash_v1_c and hash_v1_a != hash_v2
    print("SCROLL CONSISTENCY PASS" if ok else "SCROLL CONSISTENCY FAIL", flush=True)
    if not ok:
        out = os.path.join(os.environ.get("TEMP", "."), "seg_scroll_a.png")
        out2 = os.path.join(os.environ.get("TEMP", "."), "seg_scroll_b.png")
        img_a.save(out, "PNG")
        img_b.save(out2, "PNG")
        print(f"diff images saved: {out} vs {out2}", flush=True)

    window.close()
    print("PROBE OK", flush=True)


if __name__ == "__main__":
    main()
