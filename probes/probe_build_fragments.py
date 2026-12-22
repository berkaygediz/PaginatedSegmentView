# probe_build_fragments.py - fragment path measurement:

import hashlib
import sys
import time

import paginated_document_view as pdv
from PySide6.QtWidgets import QApplication

BLOCKS = 300_000
SEGMENT_BLOCKS = 25_000
CHUNK_BLOCKS = 5_000


def sha(t):
    return hashlib.sha256(t.encode("utf-8")).hexdigest()[:12]


def new_engine():
    e = pdv.PaginatedDocumentView()
    e.setReadOnly(True)
    return e


def main():
    app = QApplication(sys.argv)
    print(f"=== fragment path · {BLOCKS:,} blocks ===", flush=True)
    html = "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(BLOCKS)
    )

    t0 = time.perf_counter()
    probe = pdv.PaginatedDocumentView()
    probe.setReadOnly(True)
    super(pdv.PaginatedDocumentView, probe).setHtml(html)
    print(f"source parse: {time.perf_counter() - t0:.1f} s", flush=True)
    doc = probe.document()
    total_chars = doc.characterCount() - 1

    # block positions (for chunk alignment at BLOCK boundaries)
    t0 = time.perf_counter()
    block_pos = [b.position() for b in (doc.begin(),) if False]  # placeholder
    block_pos = []
    b = doc.begin()
    while b.isValid():
        block_pos.append(b.position())
        b = b.next()
    print(f"block map: {(time.perf_counter() - t0) * 1000:.0f} ms", flush=True)

    # segment boundaries (same rule as store._build)
    boundaries = [0]
    count = 0
    for p in block_pos:
        count += 1
        if count >= SEGMENT_BLOCKS:
            boundaries.append(p)
            count = 0
    boundaries.append(total_chars)
    seg0_end = boundaries[1]
    print(
        f"segments={len(boundaries) - 1} · seg0 blocks≈{SEGMENT_BLOCKS:,}", flush=True
    )

    src = pdv.QTextCursor(doc)

    # ---- HTML path reference (segment 0) ----
    t0 = time.perf_counter()
    src.setPosition(0)
    src.setPosition(seg0_end, pdv.QTextCursor.MoveMode.KeepAnchor)
    html0 = src.selection().toHtml()
    html_ms = (time.perf_counter() - t0) * 1000.0
    t0 = time.perf_counter()
    ref = new_engine()
    super(pdv.PaginatedDocumentView, ref).setHtml(html0)
    ref_ms = (time.perf_counter() - t0) * 1000.0
    ref_blocks = ref.document().blockCount()
    ref_chars = ref.document().characterCount()
    ref_sha = sha(ref.document().toPlainText())
    print(
        f"HTML  seg0: serialize {html_ms:.0f} ms + build {ref_ms:.0f} ms"
        f" · blocks={ref_blocks:,} chars={ref_chars:,}",
        flush=True,
    )

    # ---- fragment path, FULL segment ----
    t0 = time.perf_counter()
    src.setPosition(0)
    src.setPosition(seg0_end, pdv.QTextCursor.MoveMode.KeepAnchor)
    frag = src.selection()  # QTextDocumentFragment: no serialization
    frag_ms = (time.perf_counter() - t0) * 1000.0
    t0 = time.perf_counter()
    seg = new_engine()
    dst = pdv.QTextCursor(seg.document())
    dst.insertFragment(frag)
    ins_ms = (time.perf_counter() - t0) * 1000.0
    ok_b = seg.document().blockCount() == ref_blocks
    ok_c = seg.document().characterCount() == ref_chars
    ok_s = sha(seg.document().toPlainText()) == ref_sha
    print(
        f"FRAG  seg0: select {frag_ms:.0f} ms + insert {ins_ms:.0f} ms"
        f" · identity blocks={ok_b} chars={ok_c} sha={ok_s}",
        flush=True,
    )
    seg.deleteLater()
    app.processEvents()

    # ---- middle segment identity (trailing-separator question) ----
    mid = 6
    t0 = time.perf_counter()
    src.setPosition(boundaries[mid])
    src.setPosition(boundaries[mid + 1], pdv.QTextCursor.MoveMode.KeepAnchor)
    html_mid = src.selection().toHtml()
    refm = new_engine()
    super(pdv.PaginatedDocumentView, refm).setHtml(html_mid)
    t_html = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    src.setPosition(boundaries[mid])
    src.setPosition(boundaries[mid + 1], pdv.QTextCursor.MoveMode.KeepAnchor)
    fragm = src.selection()
    segm = new_engine()
    dstm = pdv.QTextCursor(segm.document())
    dstm.insertFragment(fragm)
    t_frag = (time.perf_counter() - t0) * 1000.0

    okm = (
        segm.document().blockCount() == refm.document().blockCount()
        and segm.document().characterCount() == refm.document().characterCount()
        and sha(segm.document().toPlainText()) == sha(refm.document().toPlainText())
    )
    print(
        f"MID  seg{mid}: html {t_html:.0f} ms vs frag {t_frag:.0f} ms"
        f" · blocks ref={refm.document().blockCount():,}"
        f" frag={segm.document().blockCount():,} · identity={okm}",
        flush=True,
    )
    refm.deleteLater()
    segm.deleteLater()
    app.processEvents()

    # ---- fragment path, CHUNKED (background slice sizing) ----

    t0 = time.perf_counter()
    seg2 = new_engine()
    dst2 = pdv.QTextCursor(seg2.document())
    times = []
    i = 0
    while i < len(block_pos) and block_pos[i] < seg0_end:
        j = min(i + CHUNK_BLOCKS, len(block_pos) - 1)
        while j > i and block_pos[j] >= seg0_end:
            j -= 1
        start = block_pos[i]
        stop = block_pos[j] if j > i else seg0_end
        c0 = time.perf_counter()
        src.setPosition(start)
        src.setPosition(stop, pdv.QTextCursor.MoveMode.KeepAnchor)
        dst2.insertFragment(src.selection())
        times.append((time.perf_counter() - c0) * 1000.0)
        i = j if j > i else i + CHUNK_BLOCKS
    chunked_ms = (time.perf_counter() - t0) * 1000.0
    ok2 = (
        seg2.document().blockCount() == ref_blocks
        and seg2.document().characterCount() == ref_chars
        and sha(seg2.document().toPlainText()) == ref_sha
    )
    print(
        f"FRAG  seg0 chunked ({CHUNK_BLOCKS:,}-block slices): total {chunked_ms:.0f} ms"
        f" · min {min(times):.0f} · max {max(times):.0f} · n={len(times)}"
        f" · identity={ok2}",
        flush=True,
    )
    seg2.deleteLater()
    ref.deleteLater()
    probe.deleteLater()

    if ok_b and ok_c and ok_s and ok2 and okm:
        print("FRAGMENT PROBE OK", flush=True)
    else:
        print("PROBE BROKEN: fragment identity failed", flush=True)


if __name__ == "__main__":
    main()
