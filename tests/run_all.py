import gc
import os
import struct
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

from paginated_segment_view import (
    SEGMENT_BLOCKS,
    SegmentedCanvas,
    SegmentedWindow,
    SegmentStore,
    __version__,
    pdv,
)


def build_html(blocks):
    return "".join(f"<p>paragraph {i} with sample text</p>" for i in range(blocks))


def main():
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")

    check("version", __version__ == "1.0.0", __version__)
    check(
        "exports",
        all(
            item is not None
            for item in (
                SEGMENT_BLOCKS,
                SegmentStore,
                SegmentedCanvas,
                SegmentedWindow,
                pdv,
            )
        ),
    )

    html = build_html(200)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "smoke.segdoc4"
        store = SegmentStore(html, segment_blocks=50)
        check("classic build", len(store.segments) >= 4, len(store.segments))
        pages = store.total_pages()
        check("pages computed", pages >= 1, pages)

        store.save(path)
        size = os.path.getsize(path)
        check("save writes file", size > 0, size)
        with open(path, "rb") as handle:
            head = handle.read(20)
            magic, count, index_off = struct.unpack("<8sIQ", head)
        check(
            "SEGDOC4 header",
            magic == b"SEGDOC4\x00"
            and count == len(store.segments)
            and index_off > 20
            and size == index_off + 16 * count,
            f"magic={magic!r} count={count} index={index_off}",
        )

        loaded = SegmentStore.load(path)
        check("load segment count", len(loaded.segments) == len(store.segments))
        check("load pages match", loaded.total_pages() == pages)
        check(
            "round-trip content",
            "paragraph 199" in loaded.segments[-1].document().toPlainText(),
        )

        cold = SegmentStore.load(path, early_cool=True)
        check(
            "cold open is lazy",
            len(cold.segments) == len(store.segments)
            and all(cold.is_cold(segment) for segment in cold.segments),
        )
        check("cold open page estimate", cold.total_pages() >= 1)
        del cold
        gc.collect()

        bad = os.path.join(tmp, "bad.segdoc4")
        with open(bad, "wb") as handle:
            handle.write(b"not a Segmentillion document")
        try:
            SegmentStore.load(bad)
            bad_rejected = False
        except ValueError:
            bad_rejected = True
        check("invalid magic rejected", bad_rejected)

        truncated = os.path.join(tmp, "truncated.segdoc4")
        with open(truncated, "wb") as handle:
            handle.write(b"SEGDOC4\x00")
        try:
            SegmentStore.load(truncated)
            truncated_rejected = False
        except ValueError:
            truncated_rejected = True
        check("truncated header rejected", truncated_rejected)

        streaming, stats = SegmentStore.from_html_streaming(html, segment_paras=50)
        check(
            "streaming build",
            len(streaming.segments) >= len(store.segments) - 1
            and streaming.total_pages() >= 1,
            stats,
        )

    passed = sum(results)
    print(f"RESULT: {passed}/{len(results)} CHECKS PASSED")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
