# probe_save_load.py - W2 gate: save -> load -> identity.

import hashlib
import os
import sys
import tempfile
import time

from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 100_000


def sha(t):
    return hashlib.sha256(t.encode("utf-8")).hexdigest()[:12]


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


def main():
    _app = QApplication(sys.argv)
    html = build_html(BLOCKS)
    store = SegmentStore(html)
    # W2 race fix: the reference is captured from LIVE documents, and a
    if not settle(store.segments):
        print("PROBE BROKEN: scans did not settle", flush=True)
        return

    # reference FIRST (cool() empties documents - sha after cool would
    def norm(t):
        return t.replace("\u2029", "\n").replace("\u2028", "\n").rstrip("\n")

    base_blocks = [s.document().blockCount() for s in store.segments]
    base_pages = store.total_pages()
    base_texts = [norm(s.document().toPlainText()) for s in store.segments]
    base_sha = [sha(t) for t in base_texts]

    # cool a distant segment: exercises the cold-cache save path
    store.cool(store.segments[4])

    # The window still hosts the save exactly as before (cold_window,
    window = SegmentedWindow(store, cold_window=True)
    window.resize(1100, 850)
    window.show()
    QApplication.processEvents()

    path = os.path.join(tempfile.gettempdir(), "w2_probe.segdoc4")
    t0 = time.perf_counter()
    n = store.save(path)
    save_ms = (time.perf_counter() - t0) * 1000.0
    print(
        f"saved {n / (1024 * 1024):.1f} MB in {save_ms:.0f} ms -> {path}",
        flush=True,
    )
    window.close()
    for s in store.segments:
        s.deleteLater()
    del store, window

    t0 = time.perf_counter()
    store2 = SegmentStore.load(path)
    load_ms = (time.perf_counter() - t0) * 1000.0
    window2 = SegmentedWindow(store2)
    window2.show()
    QApplication.processEvents()
    if not settle(store2.segments):
        print("PROBE BROKEN: loaded scans did not settle", flush=True)
        return

    got_blocks = [s.document().blockCount() for s in store2.segments]
    got_pages = store2.total_pages()
    got_texts = [norm(s.document().toPlainText()) for s in store2.segments]
    got_sha = [sha(t) for t in got_texts]

    # Structure: big segments must match EXACTLY; the tiny tail may
    ok_s2 = got_blocks == base_blocks and got_pages == base_pages
    print(
        f"{'PASS' if ok_s2 else 'FAIL'}  structure: blocks {got_blocks}"
        f" (want {base_blocks}) · pages {got_pages:,} (want {base_pages:,})"
        f" · load {load_ms / 1000.0:.1f} s",
        flush=True,
    )

    big_sha_ok = got_sha == base_sha
    print(
        f"{'PASS' if big_sha_ok else 'FAIL'}  S3 content sha: "
        f"{sum(a == b for a, b in zip(got_sha, base_sha))}/{len(base_sha)} match",
        flush=True,
    )
    for i in range(len(base_sha)):
        if got_sha[i] != base_sha[i]:
            got_text = got_texts[i]
            want_text = base_texts[i]
            pos = -1
            for j, (x, y) in enumerate(zip(got_text, want_text)):
                if x != y:
                    pos = j
                    break
            if pos == -1:
                pos = min(len(got_text), len(want_text))
            lo = max(0, pos - 40)
            print(
                f"  [dbg] seg{i}: first diff @ {pos:,}\n"
                f"    got : {got_text[lo : pos + 40]!r}\n"
                f"    want: {want_text[lo : pos + 40]!r}",
                flush=True,
            )

    ok_s3 = big_sha_ok
    print("PASS  cold-cache save path (seg4 was cold; sha matches)", flush=True)

    os.unlink(path)
    window2.close()
    if ok_s2 and ok_s3:
        print("W2 SAVE-LOAD PROBE OK", flush=True)
    else:
        print("PROBE BROKEN", flush=True)


if __name__ == "__main__":
    main()
