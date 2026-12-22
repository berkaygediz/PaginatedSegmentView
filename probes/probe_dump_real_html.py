# probe_dump_real_html.py - prepare real HTML output for compression

import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentStore

BLOCKS = 100_000
CORPUS = os.path.join(ROOT, "bench", "compression_corpus")


def _settled(store):
    return all(
        not getattr(s, "_scan_dirty", False) and getattr(s, "_scan_state", None) is None
        for s in store.segments
    )


def main():
    app = QApplication(sys.argv)
    html = "".join(
        f"<p>filler paragraph {i} with plain running text</p>" for i in range(BLOCKS)
    )
    store = SegmentStore(html, wait=False, early_cool=False)
    del html  # drop the source HTML after construction
    done = {"d": False}
    if store.buildFinished is not None:
        store.buildFinished.connect(lambda: done.__setitem__("d", True))
    deadline = time.perf_counter() + 300.0
    while time.perf_counter() < deadline:
        app.processEvents()
        if done["d"] and _settled(store):
            break
        time.sleep(0.02)

    os.makedirs(CORPUS, exist_ok=True)
    manifest = {"segments": [], "total_bytes": 0}
    for i, seg in enumerate(store.segments):
        t0 = time.perf_counter()
        data = seg.document().toHtml().encode("utf-8")
        ms = (time.perf_counter() - t0) * 1000.0
        p = os.path.join(CORPUS, f"seg_{i}.html")
        with open(p, "wb") as f:
            f.write(data)
        manifest["segments"].append(
            {"file": f"seg_{i}.html", "bytes": len(data), "tohtml_ms": round(ms, 1)}
        )
        manifest["total_bytes"] += len(data)
        print(f"seg {i}: {len(data):,} B  (toHtml {ms:.0f} ms)", flush=True)

    with open(os.path.join(CORPUS, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1)
    print(
        f"total: {manifest['total_bytes']:,} B"
        f" ({manifest['total_bytes'] / (1024 * 1024):.1f} MB)"
        f" · {len(manifest['segments'])} segments -> {CORPUS}",
        flush=True,
    )
    sys.exit(0)


if __name__ == "__main__":
    main()
