# probe_cold_open.py - COLD OPEN + SEGDOC4 gate. Format-agnostic claims

import gc
import hashlib
import os
import sys
import tempfile
import time

from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

BLOCKS = 100_000


def _html(blocks):
    return "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(blocks)
    )


def _settled(store):
    return all(
        not getattr(s, "_scan_dirty", False) and getattr(s, "_scan_state", None) is None
        for s in store.segments
    )


def _wait_build(app, store, timeout=300.0):
    done = {"d": store.buildFinished is None}
    if store.buildFinished is not None:
        store.buildFinished.connect(lambda: done.__setitem__("d", True))
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        app.processEvents()
        if done["d"] and _settled(store):
            return True
        time.sleep(0.02)
    return False


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def main():
    app = QApplication(sys.argv)

    # ---- reference build -> file ------------------------------------
    store_ref = SegmentStore(_html(BLOCKS), wait=False)
    win_ref = SegmentedWindow(store_ref)
    win_ref.resize(1100, 850)
    win_ref.show()
    app.processEvents()
    ok_ref = _wait_build(app, store_ref)
    d = tempfile.mkdtemp(prefix="cold_open_")
    path = os.path.join(d, "ref.segdoc4")
    store_ref.save(path)
    ref_blocks = [s.document().blockCount() for s in store_ref.segments]
    ref_seg_pages = [s.get_page_count() for s in store_ref.segments]
    ref_shas = [_sha(s.toPlainText()) for s in store_ref.segments]
    with open(path, "rb") as fm:
        magic = fm.read(8)
    # ordered teardown: Qt deletes the view, GC collects segments
    win_ref.close()
    win_ref.deleteLater()
    del store_ref, win_ref
    app.processEvents()
    gc.collect()
    app.processEvents()

    problems = 0

    if magic == b"SEGDOC4\x00":
        print("PASS  writer format: file is SEGDOC4")
    else:
        problems += 1
        print(f"FAIL  writer format: magic={magic!r}")

    # ---- cold open (before any window: nothing has warmed yet) ------
    store = SegmentStore.load(path, early_cool=True)
    cold = [store.is_cold(s) for s in store.segments]
    if ok_ref and len(cold) == len(ref_blocks) and all(cold):
        print(f"PASS  cold open: {sum(cold)}/{len(cold)} segments cold, none built")
    else:
        problems += 1
        print(f"FAIL  cold states: {cold} (ref build ok={ok_ref})")

    est_seg_pages = [max(1, round(b / 33)) for b in ref_blocks]
    est_total = sum(est_seg_pages)
    if store.total_pages() == est_total:
        print(
            f"PASS  total pages: {store.total_pages():,}"
            " (cold block-count estimate)"
        )
    else:
        problems += 1
        print(f"FAIL  total pages: {store.total_pages():,} want {est_total:,}")

    path2 = os.path.join(d, "cold_save.segdoc4")
    store.save(path2)
    with open(path, "rb") as fa, open(path2, "rb") as fb:
        identical = fa.read() == fb.read()
    if identical:
        print("PASS  cold save BYTE-IDENTICAL to the source file")
    else:
        problems += 1
        print("FAIL  cold save differs from the source file")

    # ---- window + far cold activation -------------------------
    win = SegmentedWindow(store, cold_window=True)
    win.resize(1100, 850)
    win.show()
    app.processEvents()
    win.activate_page(2300)  # global 0-based page -> seg 3
    seg3 = store.segments[3]
    app.processEvents()
    if (
        win._active_seg is seg3
        and not store.is_cold(seg3)
        and _sha(seg3.toPlainText()) == ref_shas[3]
        and seg3.document().blockCount() == ref_blocks[3]
    ):
        print("PASS  cold activation: seg3 warmed, sha+blocks match ref")
    else:
        problems += 1
        print(
            f"FAIL  cold activation: cold={store.is_cold(seg3)}"
            f" sha_ok={_sha(seg3.toPlainText()) == ref_shas[3]}"
            f" blocks={seg3.document().blockCount()}/{ref_blocks[3]}"
        )
    expected_after_seg3 = est_total - est_seg_pages[3] + ref_seg_pages[3]
    if store.total_pages() == expected_after_seg3:
        print("PASS  totals converged: warmed segment reports scanned pages")
    else:
        problems += 1
        print(
            f"FAIL  totals: {store.total_pages():,} want {expected_after_seg3:,}"
        )

    # ---- parity: the classic default load path ----------------------
    store2 = SegmentStore.load(path)
    blocks2 = [s.document().blockCount() for s in store2.segments]
    warm2 = not any(store2.is_cold(s) for s in store2.segments)
    if blocks2 == ref_blocks and warm2:
        print("PASS  default load parity: all warm, blocks identical")
    else:
        problems += 1
        print(f"FAIL  default load: warm={warm2} blocks={blocks2}")

    # ---- save over the SAME path -------------------------------
    store.save(path)  # mixed warm/cold-lazy; mapping must survive
    reload2 = SegmentStore.load(path, early_cool=True)
    blocks_r2 = [reload2._cold[id(s)]["blocks"] for s in reload2.segments]
    if blocks_r2 == ref_blocks:
        print("PASS  same-path save: reload structure intact")
    else:
        problems += 1
        print(f"FAIL  same-path save: reload blocks {blocks_r2}")
    p_a = os.path.join(d, "c7a.segdoc4")
    reload2.save(p_a)
    reload3 = SegmentStore.load(p_a, early_cool=True)
    p_b = os.path.join(d, "c7b.segdoc4")
    reload3.save(p_b)
    with open(p_a, "rb") as fa, open(p_b, "rb") as fb:
        idem = fa.read() == fb.read()
    if idem:
        print("PASS  idempotent round-trip: c7a == c7b byte-identical")
    else:
        problems += 1
        print("FAIL  idempotent round-trip differs")
    # offsets re-patched: force-cool seg2, warm it from the remapped file
    seg2 = store.segments[2]
    if not store.is_cold(seg2):
        store.cool(seg2)
    win.activate_page(2000)  # global 0-based page -> seg 2
    app.processEvents()
    if (
        not store.is_cold(seg2)
        and _sha(seg2.toPlainText()) == ref_shas[2]
        and seg2.document().blockCount() == ref_blocks[2]
    ):
        print("PASS  post-save warm: seg2 sha+blocks match (offsets patched)")
    else:
        problems += 1
        print(
            f"FAIL  post-save warm: cold={store.is_cold(seg2)}"
            f" sha_ok={_sha(seg2.toPlainText()) == ref_shas[2]}"
        )

    print(f"PROBLEMS: {problems}")
    if problems == 0:
        print("COLD-OPEN PROBE OK")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
