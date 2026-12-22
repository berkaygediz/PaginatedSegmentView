# probe_early_cool.py - EARLY-COOL FLUID BUILD gate (user proposal,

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


def main():
    app = QApplication(sys.argv)

    # ---- reference build (no early cool) -> file B -------------------
    store_ref = SegmentStore(_html(BLOCKS), wait=False)
    win_ref = SegmentedWindow(store_ref)
    win_ref.resize(1100, 850)
    win_ref.show()
    app.processEvents()
    ok_ref = _wait_build(app, store_ref)
    d = tempfile.mkdtemp(prefix="early_cool_")
    path_b = os.path.join(d, "ref.segdoc4")
    store_ref.save(path_b)
    ref_blocks = [s.document().blockCount() for s in store_ref.segments]
    ref_pages = store_ref.total_pages()
    seg3_sha_ref = hashlib.sha256(
        store_ref.segments[3].toPlainText().encode("utf-8")
    ).hexdigest()
    # Ordered teardown (faulthandler diag 20260926: access violation
    win_ref.close()
    win_ref.deleteLater()
    del store_ref, win_ref
    app.processEvents()
    gc.collect()
    app.processEvents()

    # ---- early-cool build -> file A ----------------------------------
    store = SegmentStore(_html(BLOCKS), wait=False, early_cool=True)
    win = SegmentedWindow(store, cold_window=True)
    win.resize(1100, 850)
    win.show()
    app.processEvents()
    problems = 0

    ok = _wait_build(app, store)
    if ok and ok_ref:
        print("PASS  E1 both builds settled")
    else:
        problems += 1
        print(f"FAIL  E1 builds settled: early={ok} ref={ok_ref}")

    pages = store.total_pages()
    if pages == ref_pages:
        print(f"PASS  E1 page math from cache: {pages:,}")
    else:
        problems += 1
        print(f"FAIL  E1 page math: early={pages:,} ref={ref_pages:,}")

    # Full quiescence first: the store's post-build drain (100 ms
    last_cold = None
    cold_since = None
    deadline = time.perf_counter() + 20.0
    while time.perf_counter() < deadline:
        app.processEvents()
        warm_busy = win._warm_timer is not None and win._warm_timer.isActive()
        debounce_busy = (
            getattr(win, "_cold_debounce", None) is not None
            and win._cold_debounce.isActive()
        )
        flags_quiet = (
            not getattr(store, "_cool_queue", [])
            and not win._warm_queue
            and not warm_busy
            and not debounce_busy
        )
        cold_now = tuple(store.is_cold(s) for s in store.segments)
        if cold_now == last_cold:
            if cold_since is None:
                cold_since = time.perf_counter()
        else:
            last_cold = cold_now
            cold_since = None
        stable = cold_since is not None and time.perf_counter() - cold_since >= 1.0
        if flags_quiet and stable:
            break
        time.sleep(0.02)
    cold = list(cold_now)
    # Expected settled state at the top viewport: the window keeps
    keep_ok = not any(cold[:2])
    others_cold = all(cold[2:])
    if keep_ok and others_cold:
        print(
            f"PASS  E2 settled: keep [0,1] warm; {sum(cold)}/{len(cold)} cold ({cold})"
        )
    else:
        problems += 1
        print(f"FAIL  E2 settled cold states: {cold}")

    path_a = os.path.join(d, "early.segdoc4")
    store.save(path_a)
    with open(path_a, "rb") as fa, open(path_b, "rb") as fb:
        identical = fa.read() == fb.read()
    if identical:
        print("PASS  E3 save byte-identical to non-early build")
    else:
        problems += 1
        print("FAIL  E3 save differs from reference build")

    # ---- E4: activate a cold segment (path) ----------------------
    win.activate_page(2300)  # global 0-based page -> seg 3
    seg3 = store.segments[3]
    app.processEvents()
    sha3 = hashlib.sha256(seg3.toPlainText().encode("utf-8")).hexdigest()
    blocks3 = seg3.document().blockCount()
    if (
        win._active_seg is seg3
        and not store.is_cold(seg3)
        and sha3 == seg3_sha_ref
        and blocks3 == ref_blocks[3]
    ):
        print("PASS  E4 cold activation: seg3 warmed, sha+blocks match ref")
    else:
        problems += 1
        print(
            f"FAIL  E4 cold activation: cold={store.is_cold(seg3)}"
            f" sha_ok={sha3 == seg3_sha_ref}"
            f" blocks={blocks3}/{ref_blocks[3]}"
        )

    print(f"PROBLEMS: {problems}")
    if problems == 0:
        print("EARLY-COOL PROBE OK")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
