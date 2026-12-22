# probe_segments.py - gates: page math + visible correctness.

import sys

import paginated_document_view as pdv
from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentStore

BLOCKS = 300_000  # beyond the wall in ONE doc (8.5k pages) - segments must handle it


def build_html(blocks):
    return "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(blocks)
    )


def settle(view, seconds=180.0):
    import time

    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        QApplication.processEvents()
        if (
            getattr(view, "_scan_dirty", False)
            or getattr(view, "_scan_state", None) is not None
        ):
            time.sleep(0.02)
        else:
            return


def main():
    _app = QApplication(sys.argv)
    html = build_html(BLOCKS)
    print(f"=== probe · {BLOCKS:,} blocks ===", flush=True)

    # Build the store (this also runs the throwaway split parse).
    import time

    t0 = time.perf_counter()
    store = SegmentStore(html)
    build_ms = (time.perf_counter() - t0) * 1000.0
    print(
        f"store built: segments={len(store.segments)} in {build_ms:.0f} ms", flush=True
    )

    # Settle every segment's scan.
    t0 = time.perf_counter()
    for i, seg in enumerate(store.segments):
        settle(seg, 60.0)
    settle_ms = (time.perf_counter() - t0) * 1000.0
    print(f"all scans settled in {settle_ms:.0f} ms", flush=True)

    # GATE 1: page math vs a monolithic reference measurement.
    ref = pdv.PaginatedDocumentView()
    ref.setReadOnly(True)
    ref_html = build_html(25_000)
    super(pdv.PaginatedDocumentView, ref).setHtml(ref_html)
    settle(ref, 60.0)
    ref_pages = ref.get_page_count()
    seg_pages = store.total_pages()
    # Segment 0 of the store holds ~the same 25k blocks as ref:
    seg0_pages = store.segments[0].get_page_count()
    delta = seg0_pages - ref_pages
    print(
        f"GATE 1 page math: monolithic(25k)={ref_pages:,} vs "
        f"segment0={seg0_pages:,} delta={delta:+d} "
        f"· full segmented total={seg_pages:,} pages in "
        f"{len(store.segments)} segments (wall escaped)",
        flush=True,
    )

    # GATE 2: visible correctness sample.
    problems = 0
    sample = max(1, seg_pages // 25)
    for i in range(0, seg_pages, sample):
        seg, page_in_seg = store.page_at(i)
        if seg is None:
            print(f"GATE 2 FAIL page {i}: no segment", flush=True)
            problems += 1
            continue
        breaks = seg._page_breaks
        if page_in_seg >= len(breaks) - 1:
            print(
                f"GATE 2 FAIL page {i}: page_in_seg {page_in_seg} >= "
                f"breaks {len(breaks) - 1}",
                flush=True,
            )
            problems += 1
            continue
        if breaks[page_in_seg + 1] - breaks[page_in_seg] <= 0:
            print(f"GATE 2 FAIL page {i}: empty page range", flush=True)
            problems += 1
    print(
        f"GATE 2 visible correctness: problems={problems} (sampled {len(range(0, seg_pages, sample))} pages)",
        flush=True,
    )

    # GATE 3: paint sanity on a middle page (dark-pixel check).
    from PySide6.QtGui import QImage

    from paginated_segment_view import SegmentedCanvas

    canvas = SegmentedCanvas(store)
    canvas.resize(1000, 1200)
    middle = store.total_pages() // 2
    step = store.segments[0].page_height + store.segments[0].page_spacing
    canvas.set_virtual_y(max(0.0, middle * step - 200))
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
    canvas.render(image)
    dark = 0
    total = 0
    for y in range(0, image.height(), 4):
        for x in range(0, image.width(), 4):
            pixel = image.pixel(x, y)
            r = (pixel >> 16) & 0xFF
            g = (pixel >> 8) & 0xFF
            b = pixel & 0xFF
            if (r + g + b) / 3 < 80:
                dark += 1
            total += 1
    ratio = dark / max(1, total)
    print(
        f"GATE 3 paint sanity: dark-ratio {ratio:.2%} "
        f"({'OK' if ratio > 0.01 else 'FAIL: page looks EMPTY'})",
        flush=True,
    )

    ok = 0 <= delta <= 2 and problems == 0 and ratio > 0.01
    print("SEGMENTS PROBE OK" if ok else "SEGMENTS PROBE FAIL", flush=True)


if __name__ == "__main__":
    main()
