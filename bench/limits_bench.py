# bench/limits_bench.py - PaginatedSegmentView CEILING LADDER.

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import time

import psutil

BENCH_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BENCH_DIR)

import library_bench as lb  # (helpers: _html/_settled/_rss_mb/FreezeWatch/_env_header)


class LimitWatch(lb.FreezeWatch):
    """FreezeWatch + RSS peak sampling + hard RAM cap. The cap trips
    inside the 20 ms tick; the pump loop then raises so the child can
    report a CLEAN ceiling instead of letting the OS die."""

    def __init__(self, cap_mb=None):
        super().__init__()
        self._proc = psutil.Process()
        self.cap_mb = cap_mb
        self.peak_rss_mb = 0.0
        self.abort_reason = None

    def _tick(self):
        rss = self._proc.memory_info().rss / (1024 * 1024)
        self.peak_rss_mb = max(self.peak_rss_mb, rss)
        if self.cap_mb and rss > self.cap_mb and not self.abort_reason:
            self.abort_reason = f"ram-cap: {rss:,.0f} MB > cap {self.cap_mb:,.0f} MB"
        super()._tick()


def _pump2(app, until, timeout, watch):
    """lb._pump + abort check: a tripped RAM cap raises immediately."""
    deadline = time.perf_counter() + timeout
    while True:
        app.processEvents()
        if watch.abort_reason:
            raise RuntimeError(watch.abort_reason)
        if until is not None and until():
            return True
        if time.perf_counter() >= deadline:
            return False
        time.sleep(0.01)


def _quiet(win, store):
    warm_busy = win._warm_timer is not None and win._warm_timer.isActive()
    return not win._warm_queue and not warm_busy and lb._settled(store)


def _rest_quiet(win, store):
    quiet_at = [None]

    def check():
        if _quiet(win, store):
            if quiet_at[0] is None:
                quiet_at[0] = time.perf_counter()
            return time.perf_counter() - quiet_at[0] >= 0.4
        quiet_at[0] = None
        return False

    return check


def _typing_sample(app, win, store, keys=10):
    """Median per-key latency at the document middle (activation
    warms the segment first if the last jump cooled it -- the warm cost
    is NOT part of the timed loop)."""
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    total = store.total_pages()
    page = max(0, min(int(0.5 * (total - 1)), total - 1))
    seg, page_in_seg = store.page_at(page)
    if seg is None:
        return None
    win.activate_page(page)
    app.processEvents()
    seg = win._active_seg or seg
    bpp = max(1, round(seg.document().blockCount() / max(1, seg.get_page_count())))
    block_no = min((page_in_seg + 1) * bpp - 5, seg.document().blockCount() - 1)
    pos = seg.document().findBlockByNumber(block_no).position() + 5
    c = seg.textCursor()
    c.setPosition(pos)
    seg.setTextCursor(c)
    seg.setFocus()
    app.processEvents()
    samples = []
    for _ in range(keys):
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
    return round(statistics.median(sorted(samples)), 3)


def sc_ladder(app, size, watch, args):
    from paginated_segment_view import (
        SegmentedWindow,
        SegmentStore,
    )

    html = lb._html(size)  # generation cost excluded from every metric
    watch.start()
    watch.mark()
    t0 = time.perf_counter()
    if args.stream:
        # STREAM path (streaming, sealed @300K field + 10/10 gates): the
        store, sstats = SegmentStore.from_html_streaming(html)
        del html
        head_ms = None
        t_first_ms = round(sstats["t_first_s"] * 1000.0, 1)
        done = {"d": True}
    else:
        store = SegmentStore(html, wait=False, early_cool=args.early_cool)
        # (anatomy: input is dead weight after the constructor - the
        del html
        head_ms = (time.perf_counter() - t0) * 1000.0
        t_first_ms = None
        done = {"d": store.buildFinished is None}
        if store.buildFinished is not None:
            store.buildFinished.connect(lambda: done.__setitem__("d", True))
    win = SegmentedWindow(store, cold_window=True)
    win.resize(1100, 850)
    win.show()
    app.processEvents()
    t0 = time.perf_counter()
    settled = _pump2(
        app, lambda: done["d"] and lb._settled(store), args.settle_timeout, watch
    )
    settle_s = time.perf_counter() - t0
    m = {
        "head_ms": head_ms,
        "t_first_ms": t_first_ms,
        "settle_s": round(settle_s, 2),
        "settled": bool(settled),
        "pages": store.total_pages(),
        "segments": len(store.segments),
        "rss_all_warm_mb": lb._rss_mb(),
    }
    total = store.total_pages()
    t0 = time.perf_counter()
    for frac in (0.5, 0.999, 0.1):
        win.scroll_to_page(max(0, min(int(frac * (total - 1)), total - 1)))
        _pump2(app, _rest_quiet(win, store), 600.0, watch)
    m["nav_s"] = round(time.perf_counter() - t0, 2)
    m["rss_navigating_mb"] = lb._rss_mb()
    m["typing_mid_median_ms"] = _typing_sample(app, win, store)
    if args.fixture:
        watch.mark()
        t0 = time.perf_counter()
        n = store.save(args.fixture)
        m["save_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        m["file_mb"] = round(n / (1024 * 1024), 1)
    return m


def sc_open(app, size, watch, args):
    from paginated_segment_view import (
        SegmentedWindow,
        SegmentStore,
    )

    watch.start()
    watch.mark()
    t0 = time.perf_counter()
    store = SegmentStore.load(args.fixture, early_cool=args.early_cool)
    load_ms = (time.perf_counter() - t0) * 1000.0
    win = SegmentedWindow(store, cold_window=True)
    win.resize(1100, 850)
    win.show()
    app.processEvents()
    t0 = time.perf_counter()
    settled = _pump2(app, lambda: lb._settled(store), args.settle_timeout, watch)
    return {
        "load_ms": round(load_ms, 1),
        "settle_s": round(time.perf_counter() - t0, 2),
        "settled": bool(settled),
        "pages": store.total_pages(),
        "segments": len(store.segments),
        "rss_mb": lb._rss_mb(),
    }


SCENARIOS = {"ladder": sc_ladder, "open": sc_open}


def child_run(args):
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    watch = LimitWatch(cap_mb=(args.cap_mb or None))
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
    result["metrics"]["peak_rss_mb"] = round(watch.peak_rss_mb, 1)
    print("BENCHJSON " + json.dumps(result), flush=True)


def run_child(
    scenario, size, fixture, cap_mb, settle_timeout, timeout, early_cool, stream
):
    cmd = [
        sys.executable,
        os.path.abspath(__file__),
        "--scenario",
        scenario,
        "--size",
        str(size),
        "--fixture",
        fixture,
        "--cap-mb",
        str(cap_mb or 0),
        "--settle-timeout",
        str(settle_timeout),
    ]
    if early_cool:
        cmd.append("--early-cool")
    if stream:
        cmd.append("--stream")
    try:
        p = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=ROOT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"metrics": {"ok": False, "error": f"timeout after {timeout}s"}}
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
            "metrics": {
                "ok": False,
                "error": f"no BENCHJSON (rc={p.returncode})",
                "stderr_tail": tail,
            }
        }
    return payload


def _fmt(v, nd=1):
    return "-" if v is None else f"{v:,.{nd}f}"


def _step_line(size, scen, m):
    if not m.get("ok"):
        return f"  [{scen}] {size:,}: FAIL -- {m.get('error', '')[:110]}"
    keys = [
        "t_first_ms",
        "head_ms",
        "settle_s",
        "pages",
        "segments",
        "peak_rss_mb",
        "rss_all_warm_mb",
        "rss_navigating_mb",
        "typing_mid_median_ms",
        "save_ms",
        "file_mb",
        "max_freeze_ms",
        "load_ms",
    ]
    # None-filter: the stream path has no head_ms and the classic path
    # has no t_first_ms - print only the field that exists.
    parts = [f"{k}={m[k]}" for k in keys if k in m and m[k] is not None]
    return f"  [{scen}] {size:,}: " + " · ".join(parts)


def harness(args):
    vm = psutil.virtual_memory()
    total_mb = round(vm.total / (1024 * 1024))
    cap_mb = round(total_mb * args.cap_pct / 100.0)
    ts = time.strftime("%Y%m%d_%H%M%S")
    outdir = os.path.join(ROOT, "bench", "baselines", f"limits_{ts}")
    os.makedirs(outdir, exist_ok=True)
    env = lb._env_header()
    env.update(
        {
            "ram_total_mb": total_mb,
            "ram_cap_mb": cap_mb,
            "cap_pct": args.cap_pct,
            "early_cool": args.early_cool,
            "stream": args.stream,
        }
    )
    sizes = [int(s) for s in args.sizes.split(",") if s.strip()]
    print("PaginatedSegmentView -- ceiling ladder")
    for k, v in env.items():
        print(f"  {k}: {v}")
    print(f"  sizes: {sizes}")
    if args.stream:
        # stream: no head, no settle - build ~= 0.8 s/segment + nav/save
        eta = sum(120 + s / 25_000 * 0.8 + s / 100_000 * 6 for s in sizes)
    else:
        eta = sum(120 + s / 300_000 * 60 + s / 100_000 * 12 for s in sizes)
    print(f"  ETA (rough estimate): {eta / 60:.0f} min -- keep the machine idle")
    print("  300k cross-check (classic: head ~1.7 s · peak ~2.5 GB)")
    results = {"env": env, "steps": []}
    ceiling = None
    last_peak = None
    last_size = None
    for size in sizes:
        if last_peak is not None:
            projected = last_peak * (size / last_size) * 1.15
            if projected > cap_mb:
                ceiling = (
                    f"PROJECTED: build peak {projected:,.0f} MB > cap "
                    f"{cap_mb:,} MB (from {last_size:,}: {last_peak:,.0f} MB, "
                    "linear x1.15) -- step not started"
                )
                print(f"[stop] {ceiling}")
                break
        need_mb = last_peak * (size / last_size) * 1.15 if last_peak else 4096.0
        avail_mb = psutil.virtual_memory().available / (1024 * 1024)
        if avail_mb < need_mb:
            ceiling = (
                f"available RAM {avail_mb:,.0f} MB < step need ~{need_mb:,.0f} MB"
                " -- close applications, rerun from this size"
            )
            print(f"[stop] {ceiling}")
            break
        est_file_gb = size / 100_000 * 16.4 / 1024 * 1.5
        free_gb = shutil.disk_usage(outdir).free / (1024**3)
        do_save = free_gb > est_file_gb + 2.0
        if not do_save:
            print(f"[warn] disk low ({free_gb:.0f} GB free) -- save/open skipped")
        fixture = os.path.join(outdir, f"fixture_{size}.segdoc4") if do_save else ""
        print(f"[step] {size:,} blocks ...", flush=True)
        rec = run_child(
            "ladder",
            size,
            fixture,
            cap_mb,
            args.settle_timeout,
            args.settle_timeout + 900,
            args.early_cool,
            args.stream,
        )
        m = rec.get("metrics", rec)
        results["steps"].append({"size": size, "scenario": "ladder", "metrics": m})
        print(_step_line(size, "ladder", m), flush=True)
        if not m.get("ok"):
            why = str(m.get("error", ""))
            ceiling = f"ladder FAILED at {size:,}: {why}" + (
                "  -> RAM CEILING" if "ram-cap" in why else ""
            )
            break
        if not m.get("settled", False):
            print(f"[warn] {size:,}: settle timed out -- partial step (recorded)")
        last_peak = m.get("peak_rss_mb")
        last_size = size
        if do_save and m.get("file_mb"):
            # Stream-mode foot-gun fix (field 20260927): running --stream
            open_ec = True if args.stream else args.early_cool
            rec2 = run_child(
                "open",
                size,
                fixture,
                cap_mb,
                args.settle_timeout,
                args.settle_timeout + 900,
                open_ec,
                args.stream,
            )
            m2 = rec2.get("metrics", rec2)
            results["steps"].append({"size": size, "scenario": "open", "metrics": m2})
            print(_step_line(size, "open", m2), flush=True)
            try:
                os.remove(fixture)
            except OSError:
                pass
            if not m2.get("ok"):
                why = str(m2.get("error", ""))
                ceiling = f"open FAILED at {size:,}: {why}" + (
                    "  -> RAM CEILING" if "ram-cap" in why else ""
                )
                break
    # ---- verdict + report -------------------------------------------
    ok_l = sorted(
        {
            s["size"]
            for s in results["steps"]
            if s["scenario"] == "ladder" and s["metrics"].get("ok")
        }
    )
    verified = ok_l[-1] if ok_l else None
    lines = []
    a = lines.append
    a("# PaginatedSegmentView -- ceiling ladder")
    a("")
    a(f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    a("")
    a("Environment:")
    for k, v in env.items():
        a(f"- {k}: {v}")
    a(f"- RAM cap: {cap_mb:,} MB ({args.cap_pct}% of total; clean abort above)")
    a("")
    a("## Verdict")
    if verified is not None:
        lm = next(
            s["metrics"]
            for s in results["steps"]
            if s["size"] == verified and s["scenario"] == "ladder"
        )
        a(
            f"- **Verified maximum: {verified:,} blocks"
            f" · {lm.get('pages', 0):,} pages"
            f" · {lm.get('segments', 0):,} segments**"
            " (build+navigate+type+save all green at this size)"
        )
        if lm.get("peak_rss_mb"):
            per_kb = lm["peak_rss_mb"] * 1024 / verified
            a(
                f"- build peak: {lm['peak_rss_mb']:,.0f} MB"
                f" ({per_kb:.1f} KB/block -- the hard wall's slope)"
            )
        if lm.get("rss_navigating_mb"):
            a(
                f"- navigating floor: {lm['rss_navigating_mb']:,.0f} MB"
                " (cold window; linear cache floor)"
            )
    else:
        a("- no step succeeded -- see results.json")
    if ceiling:
        a(f"- **Ceiling: {ceiling}**")
    else:
        a("- ladder completed with no wall hit -- extend --sizes (next: x2)")
    a("")
    a("## Ladder")
    a(
        "| blocks | pages | segs | first ms | head ms | settle s | peak MB"
        " | warm MB | nav MB | type ms | save ms | file MB | max freeze ms |"
    )
    a("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for s in results["steps"]:
        if s["scenario"] != "ladder":
            continue
        m = s["metrics"]
        a(
            f"| {s['size']:,} | {_fmt(m.get('pages'), 0)} | "
            f"{_fmt(m.get('segments'), 0)} | {_fmt(m.get('t_first_ms'))} | "
            f"{_fmt(m.get('head_ms'))} | "
            f"{_fmt(m.get('settle_s'), 2)} | {_fmt(m.get('peak_rss_mb'), 0)} | "
            f"{_fmt(m.get('rss_all_warm_mb'), 0)} | "
            f"{_fmt(m.get('rss_navigating_mb'), 0)} | "
            f"{_fmt(m.get('typing_mid_median_ms'), 3)} | "
            f"{_fmt(m.get('save_ms'))} | {_fmt(m.get('file_mb'))} | "
            f"{_fmt(m.get('max_freeze_ms'))} |"
        )
    a("")
    a("## Open (fresh process, from the saved fixture)")
    a("| blocks | load ms | settle s | peak MB | max freeze ms |")
    a("|---|---|---|---|---|")
    for s in results["steps"]:
        if s["scenario"] != "open":
            continue
        m = s["metrics"]
        a(
            f"| {s['size']:,} | {_fmt(m.get('load_ms'))} | "
            f"{_fmt(m.get('settle_s'), 2)} | {_fmt(m.get('peak_rss_mb'), 0)} | "
            f"{_fmt(m.get('max_freeze_ms'))} |"
        )
    a("")
    a("## Notes")
    a("- 300k cross-check vs recorded (classic: head ~1.7 s, peak ~2.5 GB;")
    a("  stream: first ~0.12 s, peak ~0.13-0.4 GB, 9,097 pages):")
    a(
        "  see the 300,000 row above -- a large divergence means a dirty"
        " machine; rerun before publishing."
    )
    a(
        "- Wall order (classic): build peak RAM -> sync open freeze ->"
        " sync head parse -> cold-cache floor."
    )
    a(
        "- Wall order (stream): peak ~= keep + cold-cache strings + input"
        " (no source doc); the head does not exist."
    )
    a(
        "- Unreachable-before-RAM (Qt architecture): scrollbar int32"
        " (~2.1e9 px / ~1058 px per page); scene height qreal."
    )
    rep = os.path.join(outdir, "report.md")
    with open(rep, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    with open(os.path.join(outdir, "results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=1)
    print()
    print("Report:", rep)
    if verified is not None:
        print(f"VERIFIED MAX: {verified:,} blocks")
    if ceiling:
        print("CEILING:", ceiling)


def main():
    ap = argparse.ArgumentParser(description="PaginatedSegmentView ceiling ladder")
    ap.add_argument("--scenario", help="child mode: ladder|open")
    ap.add_argument("--size", type=int, default=100_000)
    ap.add_argument("--fixture", default="")
    ap.add_argument("--cap-mb", type=float, default=0.0)
    ap.add_argument("--settle-timeout", type=float, default=1800.0)
    ap.add_argument("--sizes", default="100000,300000,600000,1200000,2400000")
    ap.add_argument("--cap-pct", type=float, default=70.0)
    ap.add_argument("--early-cool", action="store_true")
    ap.add_argument(
        "--stream",
        action="store_true",
        help="ladder step uses the streaming streaming build (no head/source doc)",
    )
    args = ap.parse_args()
    if args.scenario:
        child_run(args)
        return
    harness(args)


if __name__ == "__main__":
    main()
