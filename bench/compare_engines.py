# compare_engines.py - Segmentillion engine compare:

import argparse
import bisect
import gc
import hashlib
import sys
import time
from pathlib import Path

import PySide6
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]

from paginated_document_view import PaginatedDocumentView

from paginated_segment_view import SegmentedWindow, SegmentStore

NEEDLE = "NEEDLE_QUEST_7c3f"
REPL = "REPLACEMENT_9a1bx"  # same length as NEEDLE -> page math stays put
assert len(NEEDLE) == len(REPL)
TYPED = "quickbrownfoxjumpsoverlazydogtrails"  # 35 letters: 5 warmup + 30 measured
assert len(TYPED) == 35
WARMUP = 5
MEASURE = 30
VIEW_W, VIEW_H = 816, 960
WIN_W, WIN_H = 1000, 800
STORM_FRACS = (0.05, 0.15, 0.30, 0.45, 0.60, 0.75, 0.90, 0.05)
QUIET_MS = 600
MIN_SETTLE_MS = 1000.0
TIMEOUT_S = 240
EXACT_KEYS = {"pages", "segs", "count", "n", "chars", "calls", "sig", "hash", "via"}


# ---------------- small helpers ----------------


def spin(app, ms):
    end = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < end:
        app.processEvents()
        time.sleep(0.001)


def wait_settled(app, objs, probe, quiet_ms=QUIET_MS, timeout_s=TIMEOUT_S):
    """Spin until NO object has a pending background scan (_scan_dirty /
    _scan_state -- the flags the lab probes wait on) AND probe() is quiet.
    Returns (value, settle_ms, timed_out)."""
    spin(app, 150)  # arm _schedule_layout timers before reading the flags
    t0 = time.perf_counter()
    last = probe()
    changed = t0
    while time.perf_counter() - t0 < timeout_s:
        app.processEvents()
        time.sleep(0.01)
        pending = any(
            getattr(o, "_scan_dirty", False)
            or getattr(o, "_scan_state", None) is not None
            for o in objs
        )
        cur = probe()
        if pending or cur != last:
            last = cur
            changed = time.perf_counter()
            continue
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if (
            time.perf_counter() - changed
        ) * 1000.0 >= quiet_ms and elapsed_ms >= MIN_SETTLE_MS:
            return last, elapsed_ms, False
    return last, (time.perf_counter() - t0) * 1000.0, True


def pct(nums):
    ordered = sorted(nums)
    n = len(ordered)
    return sum(ordered) / n, ordered[min(n - 1, int(0.95 * n))]


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def sig(*parts):
    return hashlib.md5(repr(tuple(parts)).encode("utf-8")).hexdigest()[:8]


def emit(lines, line):
    lines.append(line)
    print("  " + line, flush=True)


def first_diff(a, b):
    for i, (ca, cb) in enumerate(zip(a, b)):
        if ca != cb:
            lo = max(0, i - 30)
            return f"pos={i} got={a[lo : i + 30]!r} want={b[lo : i + 30]!r}"
    return f"len {len(a)} vs {len(b)}"


def norm_text(t):
    return t.replace("\u2029", "\n").replace("\u2028", "\n").rstrip("\n")


def pages_tag(pages, size, timed_out):
    """Eye-discipline mechanized (v1 lesson: pages=1 at 100K was real and
    the harness said nothing): a page count under ~1/6 of the physical
    expectation (~33 blocks/page) means the scan never published."""
    if timed_out:
        return " TIMEOUT"
    if pages < max(1, size // 200):
        return " PAGES_SUSPICIOUS"
    return ""


def destroy(app, objs):
    for o in objs:
        if o is None:
            continue
        try:
            o.deleteLater()
        except RuntimeError, AttributeError:
            pass
    spin(app, 150)
    gc.collect()


def guarded(fn):
    """S-feature stages run against a lab API seen only via its skeleton;
    an unexpected signature must print an X line, not kill the run."""

    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - X-line reporter by design
            for a in args:
                if isinstance(a, list):
                    a.append(f"X {fn.__name__} stage_error {exc!r}")
                    break
            print(f"  X {fn.__name__} stage_error {exc!r}", flush=True)
            return None

    return wrapper


# ---------------- deterministic input generator ----------------


def block_body(i):
    if i % 5000 == 0:
        return f"Block {i:06d} quest marker {NEEDLE} sits here for search."
    return f"Block {i:06d} the quick brown fox jumps over the lazy dog."


def make_blocks(n):
    out = []
    for i in range(n):
        body = block_body(i)
        if i % 7 == 0:
            out.append(f"<p><b>{body}</b></p>")
        elif i % 11 == 0:
            out.append(f"<p><i>{body}</i></p>")
        else:
            out.append(f"<p>{body}</p>")
    return out


def expected_plain(n):
    return "\n".join(block_body(i) for i in range(n))


def expected_needles(n):
    return len(range(0, n, 5000))


# ---------------- segment store introspection ----------------


def resolve_view(el):
    if hasattr(el, "toPlainText") and hasattr(el, "document"):
        return el
    for attr in ("view", "editor", "doc"):
        cand = getattr(el, attr, None)
        if cand is not None and hasattr(cand, "toPlainText"):
            return cand
    return None


def find_segments(store):
    for name in ("segments", "_segments", "views", "_views", "docs", "_docs"):
        obj = getattr(store, name, None)
        if isinstance(obj, (list, tuple)) and obj:
            views = [resolve_view(el) for el in obj]
            if all(v is not None for v in views):
                return views, name
    return None, None


def dir_hints(store):
    cands = []
    for name in dir(store):
        if name.startswith("__"):
            continue
        try:
            obj = getattr(store, name)
        except Exception:  # noqa: BLE001 - property getters may raise; probe must not die
            obj = None
        if isinstance(obj, (list, tuple)):
            cands.append(f"{name}[{len(obj)}]")
    return ",".join(cands) or "none"


def seg_text(views):
    return "\n".join(norm_text(v.toPlainText()) for v in views)


def count_needles_doc(doc):
    cursor = QTextCursor(doc)
    count = 0
    while True:
        cursor = doc.find(NEEDLE, cursor)
        if cursor.isNull():
            return count
        count += 1


# ---------------- engine builders ----------------


def build_engine_a(app, blocks):
    view = PaginatedDocumentView()
    view.setReadOnly(False)  # QTextBrowser is read-only by default (probe v7 line 52)
    view.resize(VIEW_W, VIEW_H)
    view.show()
    view.activateWindow()
    view.raise_()
    spin(app, 200)
    t0 = time.perf_counter()
    super(PaginatedDocumentView, view).setHtml(
        "\n".join(blocks)
    )  # probe load path (v7 line 53)
    load_ms = (time.perf_counter() - t0) * 1000.0
    pages, settle_ms, timed_out = wait_settled(app, [view], view.get_page_count)
    spin(app, 200)
    return view, load_ms, settle_ms, pages, timed_out


def build_engine_s(app, blocks):
    t0 = time.perf_counter()
    store = SegmentStore(
        "\n".join(blocks)
    )  # takes ONE html string (paginated_segment_view/store.py)
    load_ms = (time.perf_counter() - t0) * 1000.0
    win = SegmentedWindow(store)
    win.resize(WIN_W, WIN_H)
    win.show()
    win.activateWindow()
    win.raise_()
    spin(app, 300)
    pages, settle_ms, timed_out = wait_settled(app, store.segments, store.total_pages)
    spin(app, 200)
    return store, win, load_ms, settle_ms, pages, timed_out


# ---------------- focus & cursor placement ----------------


def place_cursor_a(view, block_no):
    block = view.document().findBlockByNumber(block_no)
    if not block.isValid():
        return False
    view.setTextCursor(QTextCursor(block))
    return True


@guarded
def s_activate(app, win, store, block_no):
    """Activate the segment CONTAINING global block_no; caret on that"""
    segs = store.segments
    if not segs:
        return None
    base = 0
    seg = segs[-1]
    local = block_no
    for s in segs:
        n = s.document().blockCount()
        if block_no < base + n:
            seg = s
            local = block_no - base
            break
        base += n
    doc = seg.document()
    block = doc.findBlockByNumber(max(0, min(local, doc.blockCount() - 1)))
    cursor = QTextCursor(block) if block.isValid() else QTextCursor(doc)
    seg.setTextCursor(cursor)
    first = store.first_page_of(seg)
    rect = doc.documentLayout().blockBoundingRect(cursor.block())
    j = bisect.bisect_right(seg._page_breaks, rect.y()) - 1
    j = max(0, min(j, seg.get_page_count() - 1))
    win.activate_page(first + j)
    win.scroll_to_page(first + j)
    app.processEvents()
    seg.setFocus()
    app.processEvents()
    cr = seg.cursorRect().center()
    QTest.mouseClick(
        seg,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(max(1, cr.x()), max(1, cr.y())),
    )
    app.processEvents()
    return seg


# ---------------- timed stages ----------------


def type_on(app, widget, doc, stage, tim, size, engine):
    before = doc.characterCount()
    for ch in TYPED[:WARMUP]:
        QTest.keyClicks(widget, ch)
        app.processEvents()
    mid = doc.characterCount()
    if mid - before != WARMUP:
        emit(
            tim,
            f"X typing_{stage} {size} {engine} warmup_inserted={mid - before}/{WARMUP}",
        )
        return
    times = []
    for ch in TYPED[WARMUP : WARMUP + MEASURE]:
        t0 = time.perf_counter()
        QTest.keyClicks(widget, ch)
        app.processEvents()
        times.append((time.perf_counter() - t0) * 1000.0)
    got = doc.characterCount() - mid
    if got != MEASURE:
        emit(tim, f"X typing_{stage} {size} {engine} inserted={got}/{MEASURE}")
        return
    avg, p95 = pct(times)
    emit(
        tim, f"T typing_{stage} {size} {engine} avg={avg:.2f} p95={p95:.2f} n={MEASURE}"
    )


def stage_typing_a(app, view, tim, size, n_blocks):
    for stg, block_no in (
        ("first", 2),
        ("mid", n_blocks // 2),
        ("end", max(2, n_blocks - 2)),
    ):
        if not place_cursor_a(view, block_no):
            emit(tim, f"X typing_{stg} {size} A bad_block={block_no}")
            continue
        view.setFocus()
        type_on(app, view, view.document(), stg, tim, size, "A")


@guarded
def stage_typing_s(app, win, store, tim, size):
    for stg, block_no in (("first", 2), ("mid", size // 2), ("end", max(2, size - 2))):
        seg = s_activate(app, win, store, block_no)
        if seg is None:
            emit(tim, f"X typing_{stg} {size} S activate_failed")
            continue
        type_on(app, seg, seg.document(), stg, tim, size, "S")


def stage_find_a(app, view, tim, size, expected):
    t0 = time.perf_counter()
    count = count_needles_doc(view.document())
    ms = (time.perf_counter() - t0) * 1000.0
    if count != expected:
        emit(tim, f"X find {size} A count={count}/{expected}")
        return count
    emit(tim, f"T find {size} A ms={ms:.1f} count={count}")
    return count


@guarded
def stage_find_s(app, win, tim, size, expected):
    t0 = time.perf_counter()
    for _ in range(expected):
        win.find_next(NEEDLE)
        app.processEvents()
    ms = (time.perf_counter() - t0) * 1000.0
    emit(tim, f"T find {size} S ms={ms:.1f} calls={expected}")


def stage_copy_a(app, view, tim, size):
    t0 = time.perf_counter()
    view.selectAll()
    view.copy()
    ms = (time.perf_counter() - t0) * 1000.0
    clip = QApplication.clipboard().text()
    if not clip:
        emit(tim, f"X copy {size} A clipboard_empty")
        return None
    h = sha(norm_text(clip))
    emit(tim, f"T copy {size} A ms={ms:.1f} chars={len(clip)} hash={h}")
    return h


@guarded
def stage_copy_s(app, win, store, tim, size):
    seg = s_activate(app, win, store, size // 2)
    if seg is None:
        emit(tim, f"X copy {size} S activate_failed")
        return None
    t0 = time.perf_counter()
    QTest.keyClick(seg, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    app.processEvents()
    QTest.keyClick(seg, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    app.processEvents()
    ms = (time.perf_counter() - t0) * 1000.0
    clip = QApplication.clipboard().text()
    if not clip:
        emit(tim, f"X copy {size} S clipboard_empty")
        return None
    h = sha(norm_text(clip))
    emit(tim, f"T copy {size} S ms={ms:.1f} chars={len(clip)} hash={h}")
    return h


def stage_storm_a(app, view, tim, size):
    total_h = view.total_document_height()
    vals, times = [], []
    for f in STORM_FRACS:
        t0 = time.perf_counter()
        view.set_virtual_y(max(0, int(total_h * f)))
        app.processEvents()
        times.append((time.perf_counter() - t0) * 1000.0)
        vals.append((view.get_page_count(), view.verticalScrollBar().value()))
    avg, _mx = pct(times)
    s = sig(vals)
    emit(tim, f"T storm {size} A avg={avg:.2f} max={max(times):.2f} sig={s}")
    return s


@guarded
def stage_storm_s(app, win, store, tim, size):
    pages = store.total_pages()
    vals, times = [], []
    for f in STORM_FRACS:
        p = max(0, int(pages * f))
        t0 = time.perf_counter()
        win.scroll_to_page(p)
        app.processEvents()
        times.append((time.perf_counter() - t0) * 1000.0)
        vals.append((store.total_pages(), win.verticalScrollBar().value()))
    avg, _mx = pct(times)
    s = sig(vals)
    emit(tim, f"T storm {size} S avg={avg:.2f} max={max(times):.2f} sig={s}")
    return s


def stage_replace_a(app, view, tim, size, expected, expected_text):
    doc = view.document()
    t0 = time.perf_counter()
    cursor = QTextCursor(doc)
    count = 0
    while True:
        cursor = doc.find(NEEDLE, cursor)
        if cursor.isNull():
            break
        cursor.insertText(REPL)
        count += 1
    ms = (time.perf_counter() - t0) * 1000.0
    text = norm_text(view.toPlainText())
    if count != expected or text != expected_text:
        emit(
            tim,
            f"X replace {size} A count={count}/{expected} text_match={text == expected_text}",
        )
        return
    emit(tim, f"T replace {size} A ms={ms:.1f} count={count} hash={sha(text)}")


@guarded
def stage_replace_s(app, win, segs, tim, size, expected, expected_text):
    t0 = time.perf_counter()
    win.replace_all(NEEDLE, REPL)
    app.processEvents()
    ms = (time.perf_counter() - t0) * 1000.0
    spin(app, 100)
    text = seg_text(segs)
    if text != expected_text:
        emit(
            tim,
            f"X replace {size} S text_match=False detail={first_diff(text, expected_text)}",
        )
        return
    emit(
        tim, f"T replace {size} S ms={ms:.1f} count={text.count(REPL)} hash={sha(text)}"
    )


# ---------------- orchestration ----------------


def run_size(app, size, det, tim, cache):
    print(f"--- size {size} ---", flush=True)
    blocks = cache.setdefault(size, make_blocks(size))
    exp_n = expected_needles(size)
    exp_plain = expected_plain(size)
    exp_repl = exp_plain.replace(NEEDLE, REPL)

    # ---------- engine A (single document) ----------
    view, load_ms, settle_ms, pages, timed_out = build_engine_a(app, blocks)
    emit(
        tim,
        f"T setup {size} A load={load_ms:.0f} settle={settle_ms:.0f} "
        f"total={load_ms + settle_ms:.0f} pages={pages}{pages_tag(pages, size, timed_out)}",
    )
    a_blocks = view.document().blockCount()
    a_text = norm_text(view.toPlainText())
    a_find = stage_find_a(app, view, tim, size, exp_n)
    a_clip = stage_copy_a(app, view, tim, size) if det is not None else None
    a_sig = stage_storm_a(app, view, tim, size)
    stage_replace_a(app, view, tim, size, exp_n, exp_repl)
    # let the post-replace rescan finish BEFORE typing measures typing
    wait_settled(app, [view], view.get_page_count)
    stage_typing_a(app, view, tim, size, size)
    destroy(app, [view])

    # ---------- engine S (segmented) ----------
    store, win, load_ms, settle_ms, pages, timed_out = build_engine_s(app, blocks)
    segs, via = find_segments(store)
    if segs is None:
        emit(
            tim,
            f"X setup {size} S segments_accessor_not_found attrs={dir_hints(store)}",
        )
        if det is not None:
            det.append(f"O1 blocks A={a_blocks} S=none expected={size} verdict=FAIL")
            det.append(
                f"O2 text A={sha(a_text)} S=none expected={sha(exp_plain)} verdict=FAIL"
            )
            det.append(f"O3 needles A={a_find} S=none expected={exp_n} verdict=FAIL")
            det.append(f"O4 storm-sig A={a_sig} S=none")
            det.append("O5 overall verdict=FAIL")
        destroy(app, [win, store])
        return
    emit(
        tim,
        f"T setup {size} S load={load_ms:.0f} settle={settle_ms:.0f} "
        f"total={load_ms + settle_ms:.0f} pages={pages} segs={len(segs)} via={via}"
        f"{pages_tag(pages, size, timed_out)}",
    )
    s_blocks = sum(v.document().blockCount() for v in segs)
    s_text = seg_text(segs)
    s_find = sum(count_needles_doc(v.document()) for v in segs)
    stage_find_s(app, win, tim, size, exp_n)
    s_clip = stage_copy_s(app, win, store, tim, size) if det is not None else None
    s_sig = stage_storm_s(app, win, store, tim, size)
    stage_replace_s(app, win, segs, tim, size, exp_n, exp_repl)
    wait_settled(app, store.segments, store.total_pages)
    stage_typing_s(app, win, store, tim, size)

    if det is not None:
        ok1 = a_blocks in (size, size + 1) and s_blocks in (size, size + 1)
        ok2 = a_text == exp_plain and s_text == exp_plain
        ok3 = a_find == exp_n and s_find == exp_n
        det.append(
            f"O1 blocks A={a_blocks} S={s_blocks} expected={size} "
            f"verdict={'PASS' if ok1 else 'FAIL'}"
        )
        det.append(
            f"O2 text A={sha(a_text)} S={sha(s_text)} expected={sha(exp_plain)} "
            f"verdict={'PASS' if ok2 else 'FAIL'}"
        )
        if not ok2:
            det.append("O2 detail A: " + first_diff(a_text, exp_plain))
            det.append("O2 detail S: " + first_diff(s_text, exp_plain))
        if a_clip and s_clip:
            det.append(
                f"O2c clipboard A={a_clip} S={s_clip} "
                f"equal={'yes' if a_clip == s_clip else 'no'} (feature path, info)"
            )
        else:
            det.append("O2c clipboard skipped (copy stage did not produce text)")
        det.append(
            f"O3 needles A={a_find} S={s_find} expected={exp_n} "
            f"verdict={'PASS' if ok3 else 'FAIL'}"
        )
        det.append(f"O4 storm-sig A={a_sig} S={s_sig} (regression signature)")
        det.append("O5 overall verdict=" + ("PASS" if ok1 and ok2 and ok3 else "FAIL"))
    destroy(app, [win, store] + segs)


def run_s_300k(app, tim):
    size = 300000
    print(f"--- size {size} (segment view; the paginated view reaches the 2^23 wall) ---", flush=True)
    blocks = make_blocks(size)
    exp_n = expected_needles(size)
    exp_repl = expected_plain(size).replace(NEEDLE, REPL)
    store, win, load_ms, settle_ms, pages, timed_out = build_engine_s(app, blocks)
    emit(
        tim,
        f"T setup {size} S load={load_ms:.0f} settle={settle_ms:.0f} "
        f"total={load_ms + settle_ms:.0f} pages={pages} [debt]"
        f"{pages_tag(pages, size, timed_out)}",
    )
    segs, _via = find_segments(store)
    if segs is None:
        emit(
            tim,
            f"X setup {size} S segments_accessor_not_found attrs={dir_hints(store)}",
        )
        destroy(app, [win, store])
        return
    stage_replace_s(app, win, segs, tim, size, exp_n, exp_repl)
    wait_settled(app, store.segments, store.total_pages)
    for stg, block_no in (("mid", size // 2), ("end", max(2, size - 2))):
        seg = s_activate(app, win, store, block_no)
        if seg is None:
            emit(tim, f"X typing_{stg} {size} S activate_failed")
            continue
        type_on(app, seg, seg.document(), stg, tim, size, "S")
    destroy(app, [win, store] + segs)


# ---------------- baseline compare ----------------


def parse_timing(lines):
    out = {}
    for ln in lines:
        if not ln.startswith("T "):
            continue
        parts = ln.split()
        if len(parts) < 4:
            continue
        key = tuple(parts[1:4])
        kvs = {}
        for tok in parts[4:]:
            if "=" in tok:
                k, v = tok.split("=", 1)
                kvs[k] = v
        out[key] = kvs
    return out


def compare_baseline(old_path, det_new, tim_new, mode):
    old_lines = Path(old_path).read_text(encoding="utf-8").splitlines()
    old_mode = ""
    for ln in old_lines:
        if ln.startswith("MODE "):
            old_mode = ln.split(None, 1)[1].strip()
            break
    if old_mode and old_mode != mode:
        print(
            f"WARNING: baseline MODE={old_mode} vs this run MODE={mode}: "
            f"stage lists differ by design -- compare against a {mode} baseline."
        )

    def grab(lines):
        det, tim, cur = [], [], None
        for ln in lines:
            if ln.startswith("--- DETERMINISTIC"):
                cur = det
            elif ln.startswith("--- TIMING"):
                cur = tim
            elif ln.startswith("---"):
                cur = None
            elif ln.strip() and cur is not None:
                cur.append(ln.rstrip())
        return det, tim

    det_old, tim_old = grab(old_lines)
    det_new = [ln.rstrip() for ln in det_new]
    print("\n=== COMPARE vs", old_path, "===")
    if det_old == det_new:
        print(f"DETERMINISTIC: IDENTICAL ({len(det_new)} lines)")
    else:
        print("DETERMINISTIC: MISMATCH")
        for i in range(max(len(det_old), len(det_new))):
            a = det_old[i] if i < len(det_old) else "<missing>"
            b = det_new[i] if i < len(det_new) else "<missing>"
            if a != b:
                print("  old:", a)
                print("  new:", b)
    old_t = parse_timing(tim_old)
    new_t = parse_timing(tim_new)
    flags = 0
    for key in sorted(set(old_t) | set(new_t)):
        if key not in old_t:
            print(f"  REVIEW {key}: new stage, no baseline")
            flags += 1
            continue
        if key not in new_t:
            print(f"  REVIEW {key}: missing in new run")
            flags += 1
            continue
        for k, v_old in old_t[key].items():
            if k == "max":
                continue  # max-of-8 is statistically unstable; avg/p95 carry the signal
            v_new = new_t[key].get(k)
            if v_new is None:
                continue
            if k in EXACT_KEYS:
                if v_old != v_new:
                    print(
                        f"  REVIEW {key} {k}: {v_old} -> {v_new} (deterministic field)"
                    )
                    flags += 1
                continue
            try:
                fo = float(v_old)
                fn = float(v_new)
            except ValueError:
                if v_old != v_new:
                    print(f"  REVIEW {key} {k}: {v_old} -> {v_new}")
                    flags += 1
                continue
            if fo > 0 and abs(fn - fo) / fo > 0.35:
                print(f"  REVIEW {key} {k}: {fo:.1f} -> {fn:.1f} (>35% band)")
                flags += 1
    for ln in tim_new:
        if ln.startswith("X "):
            print("  INVALID:", ln)
            flags += 1
    ok = det_old == det_new and flags == 0
    print(f"COMPARE VERDICT: {'PASS' if ok else 'REVIEW'}")


# ---------------- main ----------------


def main():
    ap = argparse.ArgumentParser(description="Segmentillion engine compare (A vs S)")
    ap.add_argument(
        "--quick", action="store_true", help="10K only, fast smoke of the harness"
    )
    ap.add_argument(
        "--compare", metavar="BASELINE", help="baseline file to compare against"
    )
    args = ap.parse_args()

    app = QApplication(sys.argv)
    sizes = [10000] if args.quick else [10000, 25000, 100000, 200000]
    first = sizes[0]
    det = []
    tim = []
    cache = {}

    for size in sizes:
        run_size(app, size, det if size == first else None, tim, cache)
    if not args.quick:
        run_s_300k(app, tim)

    lines = ["=== Segmentillion engine compare ==="]
    lines.append("MODE " + ("quick" if args.quick else "full"))
    lines.append(
        f"ENV python={'.'.join(map(str, sys.version_info[:3]))} pyside={PySide6.__version__}"
    )
    lines.append(
        f"INPUT size={first} sha={sha(chr(10).join(cache[first]))} "
        f"needles={expected_needles(first)} typed={len(TYPED)}"
    )
    lines.append("--- DETERMINISTIC ---")
    lines.extend(det)
    lines.append("--- TIMING ms ---")
    lines.extend(tim)
    lines.append("--- END ---")

    print()
    print("\n".join(lines))
    out_dir = ROOT / "bench" / "baselines"
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = "quick" if args.quick else "full"
    path = out_dir / f"baseline_{tag}_{time.strftime('%Y%m%d_%H%M%S')}.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("baseline written:", path)

    if args.compare:
        compare_baseline(args.compare, det, tim, "quick" if args.quick else "full")


if __name__ == "__main__":
    main()
