# probe_stream_build.py - DESIGN PROOF: the streaming string-level

import gc
import hashlib
import os
import statistics
import sys
import tempfile
import threading
import time

import paginated_document_view as pdv
import psutil
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentStore

PHASE_B_BLOCKS = 1_200_000
SEG_PARAS = 25_000


def _para(i):
    return f"filler paragraph {i} with plain running text"


def _norm(text):
    lines = text.split("\n")
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def _settled_all(store):
    return all(
        not getattr(s, "_scan_dirty", False) and getattr(s, "_scan_state", None) is None
        for s in store.segments
    )


def _table_spans(html):
    spans = []
    i = html.find("<table")
    while i != -1:
        j = html.find("</table>", i)
        if j == -1:
            break
        spans.append((i, j + len("</table>")))
        i = html.find("<table", j)
    return spans


def split_streaming_chunks(html, seg_paras):
    """Split html at every seg_paras-th '</p>'. A boundary landing
    inside a <table>...</table> span (cells may contain <p>) extends
    to that table's end -- the string-level twin of the store's
    QTextTable boundary adjustment. Yields (chunk_html, p_count)."""
    spans = _table_spans(html)

    def inside_table(pos):
        return any(t0 < pos < t1 for t0, t1 in spans)

    start = 0
    count = 0
    idx = 0
    n = len(html)
    while idx < n:
        nxt = html.find("</p>", idx)
        if nxt == -1:
            break
        count += 1
        end = nxt + len("</p>")
        idx = end
        if count >= seg_paras:
            if inside_table(end):
                _t0, t1 = next(s for s in spans if s[0] < end < s[1])
                # swallow the paragraphs we jump over (inside the table)
                while True:
                    nxt2 = html.find("</p>", idx)
                    if nxt2 == -1 or nxt2 + len("</p>") > t1:
                        break
                    count += 1
                    idx = nxt2 + len("</p>")
                end = t1
                idx = t1
            yield html[start:end], count
            start = end
            count = 0
    tail = html[start:]
    if tail.strip():
        yield tail, count


class ThreadSampler:
    """20 ms RSS peak sampler on a daemon thread (pure psutil, no Qt
    objects) -- best-effort sampling INSIDE long C++ calls, which a
    QTimer cannot do. This is the anatomy probe's blind spot closed."""

    def __init__(self):
        self._proc = psutil.Process()
        self._stop = threading.Event()
        self._thread = None
        self.base = 0.0
        self.peak = 0.0

    def start(self):
        self._stop.clear()
        self.base = self._proc.memory_info().rss / (1024 * 1024)
        self.peak = self.base
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            rss = self._proc.memory_info().rss / (1024 * 1024)
            self.peak = max(self.peak, rss)
            self._stop.wait(0.02)

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None


def _streaming_store(app, html, seg_paras, keep, cool=True):
    """The pipeline: split the html STRING at paragraph boundaries"""
    store = SegmentStore.__new__(SegmentStore)
    store.segments = []
    store._plan = None
    store._build_timer = None
    store.buildProgress = None
    store.buildFinished = None
    store._cold = {}
    store._early_cool = cool
    store._cool_queue = []
    store._early_drain = None
    store._early_keep = set(keep)
    store._mmap = None
    store._mmap_file = None
    store._mmap_path = None

    stats = {
        "t_first": None,
        "wall_s": 0.0,
        "sethtml_ms": [],
        "scan_ms": [],
        "p_counts": [],
        "forms": [],
        "sha": hashlib.sha256(),
        "first": True,
    }
    t0 = time.perf_counter()
    for i, (chunk, p_count) in enumerate(split_streaming_chunks(html, seg_paras)):
        seg = pdv.PaginatedDocumentView()
        seg.setReadOnly(True)
        seg._host_top_margin = 0.0
        t1 = time.perf_counter()
        super(pdv.PaginatedDocumentView, seg).setHtml(chunk)
        stats["sethtml_ms"].append((time.perf_counter() - t1) * 1000.0)
        store.segments.append(seg)
        if stats["t_first"] is None:
            stats["t_first"] = time.perf_counter() - t0
        stats["p_counts"].append(p_count)
        blocks = seg.document().blockCount()
        last_empty = seg.document().lastBlock().text() == ""
        stats["forms"].append((blocks, p_count, last_empty))
        text = _norm(seg.toPlainText())
        if stats["first"]:
            stats["first"] = False
        else:
            stats["sha"].update(b"\n")
        stats["sha"].update(text.encode("utf-8"))
        t1 = time.perf_counter()
        deadline = t1 + 15.0
        while time.perf_counter() < deadline:
            app.processEvents()
            if (
                not getattr(seg, "_scan_dirty", False)
                and getattr(seg, "_scan_state", None) is None
            ):
                break
            time.sleep(0.01)
        stats["scan_ms"].append((time.perf_counter() - t1) * 1000.0)
        if cool and i not in keep:
            store.cool(seg)
        del chunk
    stats["wall_s"] = time.perf_counter() - t0
    return store, stats


def _expected_sha(n_blocks):
    h = hashlib.sha256()
    first = True
    for i in range(n_blocks):
        if first:
            first = False
        else:
            h.update(b"\n")
        h.update(_para(i).encode("utf-8"))
    return h.hexdigest()


def phase_a(app):
    problems = 0
    seg_paras = 25
    paras_before = 23
    paras_after = 40
    table_html = (
        '<table border="1" width="100%"><tr>'
        "<td><p>cell A1</p></td><td><p>cell B1</p></td></tr>"
        "<tr><td><p>cell A2</p></td><td><p>cell B2</p></td></tr></table>"
    )
    html = (
        "".join(f"<p>para {i} text</p>" for i in range(paras_before))
        + table_html
        + "".join(
            f"<p>para {i} text</p>"
            for i in range(paras_before, paras_before + paras_after)
        )
    )
    store, stats = _streaming_store(app, html, seg_paras, keep=set(), cool=False)

    table_segs = []
    for i, seg in enumerate(store.segments):
        for frame in seg.document().rootFrame().childFrames():
            if isinstance(frame, pdv.QTextTable):
                table_segs.append((i, frame))
    if len(table_segs) == 1:
        print("PASS  A1 table whole: exactly one QTextTable, one segment")
    else:
        problems += 1
        print(f"FAIL  A1 table whole: found {len(table_segs)} tables")

    if len(table_segs) == 1:
        i, table = table_segs[0]
        cells = [
            table.cellAt(r, c).firstCursorPosition().block().text()
            for r in range(table.rows())
            for c in range(table.columns())
        ]
        want = ["cell A1", "cell B1", "cell A2", "cell B2"]
        if cells == want:
            print(f"PASS  A2 table cells intact (segment {i}): {cells}")
        else:
            problems += 1
            print(f"FAIL  A2 table cells: {cells}")

    forms_ok = all(b == p or (b == p + 1 and le) for b, p, le in stats["forms"])
    total_paras = sum(stats["p_counts"])
    want_total = paras_before + 4 + paras_after
    if forms_ok and total_paras == want_total:
        print(
            f"PASS  A3 forms+conservation: {total_paras} paras == {want_total};"
            f" blocks {[b for b, _p, _le in stats['forms']]}"
        )
    else:
        problems += 1
        print(
            f"FAIL  A3 forms/conservation: paras {total_paras}"
            f" want {want_total}; forms {stats['forms']}"
        )

    want0 = paras_before + 4
    if stats["p_counts"][0] == want0:
        print(
            f"PASS  A4 boundary extension: chunk0 paras"
            f" {stats['p_counts'][0]} == {want0} (table swallowed whole)"
        )
    else:
        problems += 1
        print(
            f"FAIL  A4 boundary extension: chunk0 {stats['p_counts'][0]} want {want0}"
        )

    del store
    gc.collect()
    return problems


def phase_b(app):
    problems = 0
    html = "".join(f"<p>{_para(i)}</p>" for i in range(PHASE_B_BLOCKS))

    sampler = ThreadSampler()
    sampler.start()
    store, stats = _streaming_store(app, html, SEG_PARAS, keep={0, 1, 2})
    sampler.stop()
    del html
    gc.collect()

    bad = [
        (i, b, p, le)
        for i, (b, p, le) in enumerate(stats["forms"])
        if not (b == p or (b == p + 1 and le))
    ]
    if not bad:
        print(
            f"PASS  block forms: all {len(stats['forms'])} segments"
            " (p or p+1-trailing-empty)"
        )
    else:
        problems += 1
        print(f"FAIL  block forms: {bad[:3]}")

    if stats["sha"].hexdigest() == _expected_sha(PHASE_B_BLOCKS):
        print("PASS  full-text sha: streaming == expected (paragraph-perfect)")
    else:
        problems += 1
        print("FAIL  full-text sha differs from expected")

    med_set = statistics.median(stats["sethtml_ms"])
    med_scan = statistics.median(stats["scan_ms"])
    print(
        f"streaming perf: first-seg {stats['t_first']:.2f} s"
        f" · wall {stats['wall_s']:.1f} s"
        f" · peak {sampler.peak:,.0f} MB (base {sampler.base:,.0f},"
        f" delta {sampler.peak - sampler.base:,.0f})"
        f" · setHtml med {med_set:,.0f} / max {max(stats['sethtml_ms']):,.0f} ms"
        f" · scan med {med_scan:,.0f} ms (sequential upper bound)"
    )

    d = tempfile.mkdtemp(prefix="s2_stream_")
    p1 = os.path.join(d, "stream.segdoc4")
    store.save(p1)
    store2 = SegmentStore.load(p1, early_cool=True)
    p2 = os.path.join(d, "stream_rt.segdoc4")
    store2.save(p2)
    with open(p1, "rb") as fa, open(p2, "rb") as fb:
        ident = fa.read() == fb.read()
    if ident:
        print("PASS  segdoc4 identity: save -> cold-load -> save identical")
    else:
        problems += 1
        print("FAIL  segdoc4 round-trip differs")

    stream_blocks = [b for b, _p, _le in stats["forms"]]
    del store, store2
    gc.collect()

    # ---- reference: the current fluid build, same instrumentation ----
    html2 = "".join(f"<p>{_para(i)}</p>" for i in range(PHASE_B_BLOCKS))
    sampler2 = ThreadSampler()
    sampler2.start()
    t0 = time.perf_counter()
    ref = SegmentStore(html2, wait=False, early_cool=True)
    head_s = time.perf_counter() - t0
    del html2
    done = {"d": False}
    ref.buildFinished.connect(lambda: done.__setitem__("d", True))
    t_fb = None
    deadline = time.perf_counter() + 900.0
    while time.perf_counter() < deadline:
        app.processEvents()
        if (
            t_fb is None
            and ref.segments
            and ref.segments[0].document().blockCount() > 1
        ):
            t_fb = time.perf_counter() - t0
        if done["d"] and _settled_all(ref):
            break
        time.sleep(0.02)
    wall_ref = time.perf_counter() - t0
    sampler2.stop()

    ref_blocks = []
    for s in ref.segments:
        entry = ref._cold.get(id(s))
        ref_blocks.append(entry["blocks"] if entry else s.document().blockCount())
    print(
        f"reference perf: head {head_s:.1f} s"
        f" · first-slice-seg0 {t_fb:.2f} s"
        f" · wall {wall_ref:.1f} s"
        f" · peak {sampler2.peak:,.0f} MB"
        f" (base {sampler2.base:,.0f}, delta {sampler2.peak - sampler2.base:,.0f})"
        f" · {len(ref_blocks)} segments"
    )
    print(
        "layout note: streaming blocks"
        f" {stream_blocks[:3]}...{stream_blocks[-1:]} ({len(stream_blocks)} segs)"
        f" vs reference {ref_blocks[:3]}...{ref_blocks[-1:]} ({len(ref_blocks)})"
        " -- insertFragment's +1 trailing-block artifact dies (recorded;"
        " save/load round-trip matches the built document)"
    )

    del ref
    gc.collect()
    return problems


def main():
    app = QApplication(sys.argv)
    print("=== streaming pipeline · Phase A (table crossing) ===", flush=True)
    pa = phase_a(app)
    print("=== Phase B (1.2M streaming vs reference) ===", flush=True)
    pb = phase_b(app)
    total = pa + pb
    print(f"PROBLEMS: {total}")
    if total == 0:
        print("STREAMING PROBE OK")
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    main()
