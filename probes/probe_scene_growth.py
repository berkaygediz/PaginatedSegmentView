# probe_scene_growth.py - fluid build: does the scene rect GROW to the

import sys
import time

from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 300_000


def main():
    _app = QApplication(sys.argv)
    html = "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(BLOCKS)
    )
    print("store building (fluid)...", flush=True)
    store = SegmentStore(html, wait=False)
    win = SegmentedWindow(store)
    win.resize(1100, 850)
    win.show()
    print(f"window open · segments now={len(store.segments)}", flush=True)

    done = [False]
    if store.buildFinished is not None:
        store.buildFinished.connect(lambda: done.__setitem__(0, True))
        print("buildFinished signal: connected", flush=True)
    else:
        print("buildFinished signal: NONE (store not in fluid mode?)", flush=True)

    t0 = time.perf_counter()
    deadline = t0 + 300.0
    last_beat = 0.0
    while time.perf_counter() < deadline:
        QApplication.processEvents()
        now = time.perf_counter()
        if now - last_beat >= 5.0:
            last_beat = now
            h = win.scene_.sceneRect().height()
            step = win._step
            print(
                f"[{now - t0:5.0f} s] segments={len(store.segments)}/13"
                f" · scene={h / step:5.0f} pages"
                f" · scrollbar max={win.verticalScrollBar().maximum() / step:5.0f} pages"
                f" · finished={done[0]}",
                flush=True,
            )
        if done[0]:
            for _ in range(300):  # let the last scans publish (3 s)
                QApplication.processEvents()
                time.sleep(0.01)
            break
        time.sleep(0.02)

    h = win.scene_.sceneRect().height()
    step = win._step
    sb_max = win.verticalScrollBar().maximum()
    pages = store.total_pages()
    print(
        f"FINAL scene height={h:,.0f} px (= {h / step:,.0f} pages in scene)", flush=True
    )
    print(
        f"FINAL scrollbar max={sb_max:,} px (= {sb_max / step:,.0f} pages reachable)",
        flush=True,
    )
    print(
        f"FINAL store total_pages={pages:,} (expected ~9,097) · finished={done[0]}",
        flush=True,
    )
    ok = pages >= 9_000 and h / step >= 9_000 and sb_max / step >= 9_000 - 2 and done[0]
    print(
        f"{'PASS' if ok else 'FAIL'}  scene+scroll span the full document", flush=True
    )
    win.close()


if __name__ == "__main__":
    main()
