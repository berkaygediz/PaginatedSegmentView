# bench/library_bench.py - PaginatedSegmentView LIBRARY BENCHMARK.

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ALL_SCENARIOS = [
    "build",
    "open",
    "typing",
    "goto",
    "find_found",
    "find_notfound",
    "replace_sparse",
    "replace_dense",
    "wordflow",
    "save",
    "ram",
]

HEADLINE = [
    ("build: time-to-interactive ms", "build", "head_ms"),
    ("build: full settle s", "build", "settle_s"),
    ("open: load ms", "open", "load_ms"),
    ("open: settle s", "open", "settle_s"),
    ("typing head median ms", "typing", "typing_head_median_ms"),
    ("typing mid median ms", "typing", "typing_mid_median_ms"),
    ("typing end median ms", "typing", "typing_end_median_ms"),
    ("typing mid p95 ms", "typing", "typing_mid_p95_ms"),
    ("goto far page (cold) ms", "goto", "wall_ms"),
    ("find found (cold) ms", "find_found", "wall_ms"),
    ("find not-found (cold) ms", "find_notfound", "wall_ms"),
    ("replace sparse ms", "replace_sparse", "wall_ms"),
    ("replace dense ms", "replace_dense", "wall_ms"),
    ("replace dense: max freeze ms", "replace_dense", "max_freeze_ms"),
    ("wordflow: delete-all ms", "wordflow", "delete_ms"),
    ("wordflow: undo-all ms", "wordflow", "restore_ms"),
    ("wordflow: redo ms", "wordflow", "redo_ms"),
    ("save ms", "save", "save_ms"),
    ("save: file MB", "save", "file_mb"),
    ("RAM all-warm MB", "ram", "rss_all_warm_mb"),
    ("RAM navigating MB", "ram", "rss_navigating_mb"),
    ("RAM saved %", "ram", "saved_pct"),
]

_PROGRESS_KEY = {
    "build": "settle_s",
    "open": "load_ms",
    "typing": "typing_mid_median_ms",
    "goto": "wall_ms",
    "find_found": "wall_ms",
    "find_notfound": "wall_ms",
    "replace_sparse": "wall_ms",
    "replace_dense": "wall_ms",
    "wordflow": "restore_ms",
    "save": "save_ms",
    "ram": "saved_pct",
}


# ---------------------------------------------------------- child side


def _html(blocks):
    return "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(blocks)
    )


def _rss_mb():
    import psutil

    return round(psutil.Process().memory_info().rss / (1024 * 1024), 1)


def _settled(store):
    return all(
        not getattr(s, "_scan_dirty", False) and getattr(s, "_scan_state", None) is None
        for s in store.segments
    )


def _pump(app, seconds=0.0, until=None, timeout=600.0):
    deadline = time.perf_counter() + (timeout if until is not None else seconds)
    while True:
        app.processEvents()
        if until is not None:
            if until():
                return True
            if time.perf_counter() >= deadline:
                return False
        elif time.perf_counter() >= deadline:
            return True
        time.sleep(0.01)


class FreezeWatch:
    """20 ms watchdog. mark() resets RIGHT BEFORE the measured
    work, so pre-measurement pumping never counts as a freeze."""

    def __init__(self):
        from PySide6.QtCore import QTimer

        self._timer = QTimer()
        self._timer.setInterval(20)
        self._timer.timeout.connect(self._tick)
        self.last = time.perf_counter()
        self.max_gap_ms = 0.0
        self.sum_100ms = 0.0
        self.count_250ms = 0

    def start(self):
        self.mark()
        self._timer.start()

    def mark(self):
        self.last = time.perf_counter()

    def _tick(self):
        now = time.perf_counter()
        gap = (now - self.last) * 1000.0
        self.last = now
        self.max_gap_ms = max(self.max_gap_ms, gap)
        if gap >= 100.0:
            self.sum_100ms += gap
        if gap >= 250.0:
            self.count_250ms += 1

    def report(self):
        return {
            "max_freeze_ms": round(self.max_gap_ms, 1),
            "freeze_sum_100ms": round(self.sum_100ms, 1),
            "freezes_over_250ms": self.count_250ms,
        }


def _make_store_sync(app, size):
    from paginated_segment_view import SegmentStore

    store = SegmentStore(_html(size), wait=True)
    _pump(app, until=lambda: _settled(store), timeout=300.0)
    return store


def _make_window(app, store, cold=False):
    from paginated_segment_view import SegmentedWindow

    win = SegmentedWindow(store, cold_window=cold)
    win.resize(1100, 850)
    win.show()
    app.processEvents()
    return win


def _quiet(win, store):
    """Machine-quiet test for rest windows. goto v4: the sustained-"""
    warm_busy = win._warm_timer is not None and win._warm_timer.isActive()
    debounce_busy = (
        getattr(win, "_cold_debounce", None) is not None
        and win._cold_debounce.isActive()
    )
    return (
        not win._warm_queue and not warm_busy and not debounce_busy and _settled(store)
    )


def _sha(store):
    text = "".join(seg.toPlainText() for seg in store.segments)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _blocks_str(store):
    return ",".join(str(s.document().blockCount()) for s in store.segments)


# ---------------------------------------------------------- scenarios


def sc_make_fixture(app, size, watch, args):
    store = _make_store_sync(app, size)
    n = store.save(args.fixture)
    return {
        "fixture_mb": round(n / (1024 * 1024), 1),
        "pages": store.total_pages(),
    }


def sc_build(app, size, watch, args):
    from paginated_segment_view import SegmentStore

    html = _html(size)  # generation cost excluded from every metric
    watch.start()
    watch.mark()
    t0 = time.perf_counter()
    store = SegmentStore(html, wait=False)
    del html  # dead weight after the constructor (anatomy probe)
    head_ms = (time.perf_counter() - t0) * 1000.0
    done = {"d": store.buildFinished is None}
    if store.buildFinished is not None:
        store.buildFinished.connect(lambda: done.__setitem__("d", True))
    _make_window(app, store, cold=False)
    t0 = time.perf_counter()
    _pump(app, until=lambda: done["d"] and _settled(store), timeout=900.0)
    settle_s = time.perf_counter() - t0
    return {
        "head_ms": round(head_ms, 1),
        "settle_s": round(settle_s, 2),
        "pages": store.total_pages(),
        "segments": len(store.segments),
        "rss_all_warm_mb": _rss_mb(),
        "content_sha": _sha(store)[:12],
        "blocks": _blocks_str(store),
    }


def sc_open(app, size, watch, args):
    from paginated_segment_view import (
        SegmentedWindow,
        SegmentStore,
    )

    watch.start()
    watch.mark()
    t0 = time.perf_counter()
    store = SegmentStore.load(args.fixture)
    load_ms = (time.perf_counter() - t0) * 1000.0
    t0 = time.perf_counter()
    win = SegmentedWindow(store, cold_window=False)
    win.resize(1100, 850)
    win.show()
    app.processEvents()
    window_ms = (time.perf_counter() - t0) * 1000.0
    t0 = time.perf_counter()
    _pump(app, until=lambda: _settled(store), timeout=300.0)
    settle_s = time.perf_counter() - t0
    return {
        "load_ms": round(load_ms, 1),
        "window_ms": round(window_ms, 1),
        "settle_s": round(settle_s, 2),
        "pages": store.total_pages(),
        "rss_mb": _rss_mb(),
    }


def sc_typing(app, size, watch, args):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    store = _make_store_sync(app, size)
    win = _make_window(app, store, cold=False)
    watch.start()
    out = {}
    total = store.total_pages()
    for label, frac in (("head", 0.002), ("mid", 0.5), ("end", 0.995)):
        page = max(0, min(int(frac * (total - 1)), total - 1))
        seg, page_in_seg = store.page_at(page)
        win.activate_page(page)
        app.processEvents()
        bpp = max(1, round(seg.document().blockCount() / max(1, seg.get_page_count())))
        block_no = min((page_in_seg + 1) * bpp - 5, seg.document().blockCount() - 1)
        pos = seg.document().findBlockByNumber(block_no).position() + 5
        c = seg.textCursor()
        c.setPosition(pos)
        seg.setTextCursor(c)
        seg.setFocus()
        app.processEvents()
        watch.mark()
        samples = []
        for _ in range(30):
            ev = QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_X,
                Qt.KeyboardModifier.NoModifier,
                "x",
            )
            t0 = time.perf_counter()
            QApplication.sendEvent(seg, ev)
            samples.append((time.perf_counter() - t0) * 1000.0)
            app.processEvents()
        s = sorted(samples)
        out[f"typing_{label}_median_ms"] = round(statistics.median(s), 3)
        out[f"typing_{label}_p95_ms"] = round(s[int(len(s) * 0.95) - 1], 3)
        out[f"typing_{label}_max_ms"] = round(s[-1], 3)
    return out


def sc_goto(app, size, watch, args):
    store = _make_store_sync(app, size)
    win = _make_window(app, store, cold=True)
    _pump(app, 3.0)  # initial rebalance cools the far segments
    # goto diagnosis (v3): two guards failed to kill the 407 ms mode
    total = store.total_pages()
    target_page = max(0, total - 10)
    target_seg, _t = store.page_at(target_page)
    if target_seg is None:
        target_seg = store.segments[-1]
    warm_calls = {"n": 0}
    base_warm = store.warm

    def counting_warm(seg):
        warm_calls["n"] += 1
        return base_warm(seg)

    store.warm = counting_warm
    guard_ok = _pump(
        app,
        until=lambda: store.is_cold(target_seg) and _quiet(win, store),
        timeout=20.0,
    )
    target_cold_at_start = store.is_cold(target_seg)
    watch.start()
    watch.mark()
    t0 = time.perf_counter()
    win.scroll_to_page(target_page)
    quiet_at = [None]

    def _check():
        if _quiet(win, store):
            if quiet_at[0] is None:
                quiet_at[0] = time.perf_counter()
            return time.perf_counter() - quiet_at[0] >= 0.4
        quiet_at[0] = None
        return False

    ok = _pump(app, until=_check, timeout=180.0)
    wall_ms = (time.perf_counter() - t0) * 1000.0
    cold_after = [store.is_cold(s) for s in store.segments]
    return {
        "wall_ms": round(wall_ms, 1),
        "settled": bool(ok),
        "guard_ok": bool(guard_ok),
        "target_cold_at_start": bool(target_cold_at_start),
        "warm_calls": warm_calls["n"],
        "cold_after": cold_after,
    }


def _find_run(app, size, watch, needle):
    store = _make_store_sync(app, size)
    win = _make_window(app, store, cold=True)
    _pump(app, 3.0)
    watch.start()
    watch.mark()
    t0 = time.perf_counter()
    found = win.find_next(needle)
    wall_ms = (time.perf_counter() - t0) * 1000.0
    return {"wall_ms": round(wall_ms, 1), "found": bool(found)}


def sc_find_found(app, size, watch, args):
    res = _find_run(app, size, watch, f"filler paragraph {size - 2} with")
    return {"wall_ms": res["wall_ms"], "found_ok": res["found"]}


def sc_find_notfound(app, size, watch, args):
    res = _find_run(app, size, watch, "zzqqxx")
    return {"wall_ms": res["wall_ms"], "notfound_ok": not res["found"]}


def _replace_run(app, size, watch, needle, repl):
    store = _make_store_sync(app, size)
    win = _make_window(app, store, cold=False)
    done = {"d": False, "count": 0}

    def _on_done(count):
        done["d"] = True
        done["count"] = count

    win.replaceFinished.connect(_on_done)
    watch.start()
    watch.mark()
    t0 = time.perf_counter()
    win.replace_all_async(needle, repl)
    _pump(app, until=lambda: done["d"], timeout=900.0)
    wall_ms = (time.perf_counter() - t0) * 1000.0
    verify = win.find_next(repl)
    return {
        "wall_ms": round(wall_ms, 1),
        "count": done["count"],
        "verify_ok": bool(verify),
    }


def sc_replace_sparse(app, size, watch, args):
    return _replace_run(app, size, watch, f"paragraph {size // 2} with", "EDITED with")


def sc_replace_dense(app, size, watch, args):
    return _replace_run(app, size, watch, "plain running", "edited running")


def sc_wordflow(app, size, watch, args):
    import paginated_document_view as pdv

    store = _make_store_sync(app, size)
    win = _make_window(app, store, cold=False)
    baseline = [s.document().blockCount() for s in store.segments]
    total_pages = store.total_pages()
    watch.start()
    for seg in store.segments:
        c = seg.textCursor()
        c.select(pdv.QTextCursor.SelectionType.Document)
        seg.setTextCursor(c)
    watch.mark()
    t0 = time.perf_counter()
    for seg in store.segments:
        seg.document().setUndoRedoEnabled(True)
        c = seg.textCursor()
        c.removeSelectedText()
        seg.setTextCursor(c)
    win._collapse_if_all_empty()
    # delete timer closes BEFORE any pumping: delete_ms = the pure
    delete_ms = (time.perf_counter() - t0) * 1000.0
    # bench-side: page counts publish ASYNC after a wholesale
    _pump(app, until=lambda: store.total_pages() == 1, timeout=30.0)
    pages_after_delete = store.total_pages()
    collapse_ok = len(store.segments) == 1
    watch.mark()
    t0 = time.perf_counter()
    win._group_restore(undo=True)
    _pump(
        app,
        until=lambda: (
            win._restore_state is None
            and len(store.segments) == len(baseline)
            and _settled(store)
        ),
        timeout=600.0,
    )
    restore_ms = (time.perf_counter() - t0) * 1000.0
    blocks_ok = [s.document().blockCount() for s in store.segments] == baseline
    pages_after_restore = store.total_pages()
    watch.mark()
    t0 = time.perf_counter()
    win._group_restore(undo=False)
    _pump(
        app,
        until=lambda: win._restore_state is None and store.total_pages() == 1,
        timeout=600.0,
    )
    redo_ms = (time.perf_counter() - t0) * 1000.0
    return {
        "delete_ms": round(delete_ms, 1),
        "restore_ms": round(restore_ms, 1),
        "redo_ms": round(redo_ms, 1),
        "delete_ok": pages_after_delete == 1,
        "collapse_ok": bool(collapse_ok),
        "pages_after_delete": pages_after_delete,
        "restore_ok": bool(blocks_ok and pages_after_restore == total_pages),
        "redo_ok": store.total_pages() == 1,
    }


def sc_save(app, size, watch, args):
    import tempfile

    from paginated_segment_view import SegmentStore

    store = _make_store_sync(app, size)
    sha_before = _sha(store)
    d = tempfile.mkdtemp(prefix="libbench_save_")
    p1 = os.path.join(d, "rt1.segdoc4")
    p2 = os.path.join(d, "rt2.segdoc4")
    watch.start()
    watch.mark()
    t0 = time.perf_counter()
    n1 = store.save(p1)
    save_ms = (time.perf_counter() - t0) * 1000.0
    t0 = time.perf_counter()
    loaded = SegmentStore.load(p1)
    load_ms = (time.perf_counter() - t0) * 1000.0
    watch.mark()
    t0 = time.perf_counter()
    loaded.save(p2)
    save2_ms = (time.perf_counter() - t0) * 1000.0
    with open(p1, "rb") as f1, open(p2, "rb") as f2:
        byte_identical = f1.read() == f2.read()
    return {
        "save_ms": round(save_ms, 1),
        "load_ms": round(load_ms, 1),
        "save2_ms": round(save2_ms, 1),
        "file_mb": round(n1 / (1024 * 1024), 1),
        "byte_identical": bool(byte_identical),
        "sha_match": bool(_sha(loaded) == sha_before),
    }


def sc_ram(app, size, watch, args):
    store = _make_store_sync(app, size)
    rss_build = _rss_mb()
    win = _make_window(app, store, cold=True)
    total = store.total_pages()
    rest = 3.5 if size <= 100_000 else 5.0
    for frac in (0.5, 0.999, 0.25, 0.75, 0.0):
        win.scroll_to_page(max(0, min(int(frac * (total - 1)), total - 1)))
        _pump(app, rest)
    rss_nav = _rss_mb()
    saved_pct = round(100.0 * (1.0 - rss_nav / rss_build), 1) if rss_build else 0.0
    return {
        "rss_all_warm_mb": rss_build,
        "rss_navigating_mb": rss_nav,
        "saved_pct": saved_pct,
    }


SCENARIOS = {
    "make_fixture": sc_make_fixture,
    "build": sc_build,
    "open": sc_open,
    "typing": sc_typing,
    "goto": sc_goto,
    "find_found": sc_find_found,
    "find_notfound": sc_find_notfound,
    "replace_sparse": sc_replace_sparse,
    "replace_dense": sc_replace_dense,
    "wordflow": sc_wordflow,
    "save": sc_save,
    "ram": sc_ram,
}


def child_run(args):
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    watch = FreezeWatch()
    result = {
        "scenario": args.scenario,
        "size": args.size,
        "ts": time.strftime("%H:%M:%S"),
    }
    try:
        metrics = SCENARIOS[args.scenario](app, args.size, watch, args)
        metrics.update(watch.report())
        metrics["ok"] = True
        result["metrics"] = metrics
    except Exception as e:  # noqa: BLE001 - a bench child must never die silently
        import traceback

        result["metrics"] = {
            "ok": False,
            "error": f"{type(e).__name__}: {e}",
            "traceback_tail": traceback.format_exc()[-800:],
        }
        result["metrics"].update(watch.report())
    print("BENCHJSON " + json.dumps(result), flush=True)


# -------------------------------------------------------- harness side


def run_child(scenario, size, fixture, timeout):
    cmd = [
        sys.executable,
        os.path.abspath(__file__),
        "--scenario",
        scenario,
        "--size",
        str(size),
        "--fixture",
        fixture,
    ]
    try:
        p = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=ROOT,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timeout after {timeout}s"}
    payload = None
    for line in (p.stdout or "").splitlines():
        if line.startswith("BENCHJSON "):
            try:
                payload = json.loads(line[len("BENCHJSON ") :])
            except json.JSONDecodeError:
                payload = None
    if payload is None:
        tail = "\n".join((p.stderr or "").splitlines()[-15:])
        return {
            "ok": False,
            "error": f"no BENCHJSON (rc={p.returncode})",
            "stderr_tail": tail,
        }
    return payload


def aggregate(runs):
    numeric, gates, ident, errors = {}, {}, {}, []
    for r in runs:
        if not r.get("ok"):
            errors.append(str(r.get("error", "unknown")))
            continue
        for k, v in r.items():
            if k in ("ok", "error", "traceback_tail", "stderr_tail"):
                continue
            if isinstance(v, bool):
                gates.setdefault(k, []).append(v)
            elif isinstance(v, (int, float)):
                numeric.setdefault(k, []).append(float(v))
            elif isinstance(v, str):
                ident.setdefault(k, set()).add(v)
    return numeric, gates, ident, errors


def _med(numeric, key):
    vals = numeric.get(key)
    return statistics.median(vals) if vals else None


def _flatness(results):
    mids = {}
    for size, scens in results.items():
        numeric, _, _, _ = aggregate(scens.get("typing", []))
        v = _med(numeric, "typing_mid_median_ms")
        if v:
            mids[int(size)] = v
    ratio = None
    if len(mids) >= 2:
        lo, hi = min(mids), max(mids)
        if mids[lo] > 0:
            ratio = mids[hi] / mids[lo]
    return mids, ratio


def write_report(outdir, env, sizes, scen_list, results, runs_n):
    lines = []
    a = lines.append
    a("# PaginatedSegmentView -- library benchmark")
    a("")
    a(f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    a("")
    a("Environment:")
    for k, v in env.items():
        a(f"- {k}: {v}")
    a(f"- runs per (scenario, size): {runs_n} -- fresh process each")
    a(
        "- freeze profile: 20 ms watchdog (max gap, sum of gaps >=100 ms, count >=250 ms)"
    )
    a("- discipline: idle machine; repeat measurements and reject noisy spreads")
    a("")
    a("## Gates")
    gate_bad = []
    for size in sizes:
        for s in scen_list:
            runs = results[str(size)].get(s, [])
            if not runs:
                continue
            numeric, gates, ident, errors = aggregate(runs)
            for k, vals in gates.items():
                okall = all(vals) and len(vals) == runs_n
                if not okall:
                    gate_bad.append(f"{s}/{size}/{k}")
                a(
                    f"- [{'PASS' if okall else 'FAIL'}] {s} {size:,}: "
                    f"{k} {sum(vals)}/{len(vals)}"
                )
            for k, vals in ident.items():
                okall = len(vals) == 1
                if not okall:
                    gate_bad.append(f"{s}/{size}/{k}")
                a(
                    f"- [{'PASS' if okall else 'FAIL'}] {s} {size:,}: "
                    f"{k} identical ({len(vals)} distinct)"
                )
            if errors:
                gate_bad.append(f"{s}/{size}/run-errors")
                a(
                    f"- [FAIL] {s} {size:,}: {len(errors)} run error(s)"
                    " -- see results.json"
                )
    mids, ratio = _flatness(results)
    if ratio is not None:
        lo, hi = min(mids), max(mids)
        okr = ratio <= 1.5
        if not okr:
            gate_bad.append("typing-flatness")
        a(
            f"- [{'PASS' if okr else 'FAIL'}] typing size-flatness: "
            f"mid {hi:,} / mid {lo:,} = {ratio:.2f} (limit 1.50)"
        )
    a("")
    a("## Headline (medians)")
    a("| metric | " + " | ".join(f"{s:,}" for s in sizes) + " |")
    a("|---" * (len(sizes) + 1) + "|")
    for label, scen, key in HEADLINE:
        row = [label]
        for size in sizes:
            numeric, _, _, _ = aggregate(results[str(size)].get(scen, []))
            v = _med(numeric, key)
            row.append("-" if v is None else f"{v:,.1f}")
        a("| " + " | ".join(row) + " |")
    freeze_row = ["largest freeze (any scenario) ms"]
    for size in sizes:
        worst = 0.0
        for s in scen_list:
            numeric, _, _, _ = aggregate(results[str(size)].get(s, []))
            v = _med(numeric, "max_freeze_ms")
            if v and v > worst:
                worst = v
        freeze_row.append(f"{worst:,.1f}")
    a("| " + " | ".join(freeze_row) + " |")
    a("")
    for size in sizes:
        a(f"## Detail -- {size:,} blocks")
        for s in scen_list:
            runs = results[str(size)].get(s, [])
            if not runs:
                continue
            numeric, gates, ident, errors = aggregate(runs)
            n_ok = len([r for r in runs if r.get("ok")])
            a(f"### {s}  (n={n_ok})")
            a("| metric | median | min | max | spread % |")
            a("|---|---|---|---|---|")
            for k in sorted(numeric):
                vals = numeric[k]
                med = statistics.median(vals)
                spread = (max(vals) - min(vals)) / med * 100.0 if med > 0 else 0.0
                flag = " (!)" if spread > 25.0 else ""
                a(
                    f"| {k} | {med:,.2f} | {min(vals):,.2f} "
                    f"| {max(vals):,.2f} | {spread:.0f}{flag} |"
                )
            a("")
    rep = os.path.join(outdir, "report.md")
    with open(rep, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    with open(os.path.join(outdir, "results.json"), "w", encoding="utf-8") as f:
        json.dump({"env": env, "runs": results}, f, indent=1)
    return rep, gate_bad


def _env_header():
    env = {
        "python": platform.python_version(),
        "os": f"{platform.system()} {platform.release()}",
        "cpu": platform.processor() or "n/a",
        "logical_cores": os.cpu_count(),
    }
    try:
        import psutil

        env["ram_gb"] = round(psutil.virtual_memory().total / (1024**3), 1)
    except ImportError:
        env["ram_gb"] = "n/a"
    try:
        import PySide6

        env["pyside6"] = PySide6.__version__
    except ImportError:
        env["pyside6"] = "n/a"
    return env


def _progress_note(s, m):
    if not m.get("ok"):
        return "FAIL " + str(m.get("error", ""))[:100]
    k = _PROGRESS_KEY.get(s)
    if k and k in m:
        return f"{k}={m[k]}"
    return "ok"


def harness(args):
    sizes = [int(s) for s in args.sizes.split(",") if s.strip()]
    if args.scenarios.lower() == "all":
        scen_list = list(ALL_SCENARIOS)
    else:
        scen_list = [s.strip() for s in args.scenarios.split(",") if s.strip()]
    for s in scen_list:
        if s not in SCENARIOS:
            sys.exit(f"unknown scenario: {s}")
    ts = time.strftime("%Y%m%d_%H%M%S")
    outdir = os.path.join(ROOT, "bench", "baselines", f"library_bench_{ts}")
    os.makedirs(outdir, exist_ok=True)
    env = _env_header()
    print("PaginatedSegmentView library benchmark")
    for k, v in env.items():
        print(f"  {k}: {v}")
    print(f"  sizes: {sizes} · runs: {args.runs} · scenarios: {len(scen_list)}")
    print("  Hands off the machine until the run finishes.")
    print(f"  ETA (estimate): {len(sizes) * len(scen_list) * args.runs * 45:.0f} s")
    results = {}
    for size in sizes:
        fixture = os.path.join(outdir, f"fixture_{size}.segdoc4")
        print(f"[fixture] building + saving {size:,} blocks ...", flush=True)
        fix = run_child("make_fixture", size, fixture, timeout=1200)
        if not fix.get("metrics", {}).get("ok"):
            print("FIXTURE FAILED:", fix)
            sys.exit(1)
        print(
            f"[fixture] {fix['metrics']['fixture_mb']} MB · "
            f"{fix['metrics']['pages']:,} pages",
            flush=True,
        )
        results.setdefault(str(size), {})
        total = len(scen_list) * args.runs
        n = 0
        for s in scen_list:
            runs = []
            for i in range(args.runs):
                n += 1
                print(
                    f"[{n}/{total}] {s} {size:,} run {i + 1}/{args.runs} ...",
                    end="",
                    flush=True,
                )
                rec = run_child(s, size, fixture, timeout=1800)
                m = rec.get("metrics", rec)
                runs.append(m)
                print("  " + _progress_note(s, m), flush=True)
            results[str(size)][s] = runs
    rep, gate_bad = write_report(outdir, env, sizes, scen_list, results, args.runs)
    print()
    print("Report:", rep)
    print("Raw:", os.path.join(outdir, "results.json"))
    if gate_bad:
        print("GATES RED:", ", ".join(gate_bad))
        sys.exit(1)
    print("ALL GATES GREEN")


def main():
    ap = argparse.ArgumentParser(description="PaginatedSegmentView library benchmark")
    ap.add_argument("--scenario", help="child mode: one scenario, prints BENCHJSON")
    ap.add_argument("--size", type=int, default=100_000)
    ap.add_argument("--fixture", default="")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--sizes", default="100000")
    ap.add_argument("--scenarios", default="all")
    args = ap.parse_args()
    if args.scenario:
        child_run(args)
        return
    harness(args)


if __name__ == "__main__":
    main()
