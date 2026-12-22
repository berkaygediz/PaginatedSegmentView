# probe_build_phases.py - build phase measurements:

import sys
import time

import paginated_document_view as pdv
from PySide6.QtWidgets import QApplication

BLOCKS = 300_000
SEGMENT_BLOCKS = 25_000


def main():
    app = QApplication(sys.argv)
    print(f"=== build phases · {BLOCKS:,} blocks ===", flush=True)
    html = "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(BLOCKS)
    )

    t0 = time.perf_counter()
    probe = pdv.PaginatedDocumentView()
    probe.setReadOnly(True)
    super(pdv.PaginatedDocumentView, probe).setHtml(html)
    probe_ms = (time.perf_counter() - t0) * 1000.0
    print(f"PH1 probe parse: {probe_ms / 1000.0:.1f} s", flush=True)

    t0 = time.perf_counter()
    doc = probe.document()
    boundaries = [0]
    count = 0
    block = doc.begin()
    while block.isValid():
        count += 1
        if count >= SEGMENT_BLOCKS:
            boundaries.append(block.position())
            count = 0
        block = block.next()
    boundaries.append(doc.characterCount() - 1)
    bnd_ms = (time.perf_counter() - t0) * 1000.0
    print(
        f"PH2 boundaries ({len(boundaries) - 1} segments): {bnd_ms:.0f} ms", flush=True
    )

    t0 = time.perf_counter()
    parts = []
    cursor = pdv.QTextCursor(doc)
    for i in range(len(boundaries) - 1):
        cursor.setPosition(boundaries[i])
        cursor.setPosition(boundaries[i + 1], pdv.QTextCursor.MoveMode.KeepAnchor)
        parts.append(cursor.selection().toHtml())
    ext_ms = (time.perf_counter() - t0) * 1000.0
    print(f"PH3 extract {len(parts)} html parts: {ext_ms / 1000.0:.1f} s", flush=True)

    times = []
    for idx, part in enumerate(parts):
        t0 = time.perf_counter()
        seg = pdv.PaginatedDocumentView()
        seg.setReadOnly(True)
        super(pdv.PaginatedDocumentView, seg).setHtml(part)
        times.append((time.perf_counter() - t0) * 1000.0)
        seg.deleteLater()
        app.processEvents()
    build_total = sum(times)
    print(
        f"PH4 per-segment build: total {build_total / 1000.0:.1f} s"
        f" · min {min(times):.0f} ms · max {max(times):.0f} ms"
        f" · avg {build_total / len(times):.0f} ms",
        flush=True,
    )

    total = probe_ms + bnd_ms + ext_ms + build_total
    print(f"TOTAL: {total / 1000.0:.1f} s (field: 12.4-14.7 s)", flush=True)
    print("BUILD PHASES PROBE OK", flush=True)


if __name__ == "__main__":
    main()
