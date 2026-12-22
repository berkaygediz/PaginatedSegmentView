# probe_dump_real_text_corpus.py - build a real-text corpus from a plain

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentStore

CORPUS = os.path.join(ROOT, "bench", "compression_corpus_real")


def _settled(store):
    return all(
        not getattr(s, "_scan_dirty", False) and getattr(s, "_scan_state", None) is None
        for s in store.segments
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, help="real prose .txt file")
    args = ap.parse_args()

    with open(args.source, encoding="utf-8", errors="replace") as f:
        raw = f.read()
    paras = [p.strip() for p in raw.split("\n\n") if p.strip()]
    split_mode = "blank-line"
    if len(paras) < 50:
        # A long document may contain only a few very long single-line
        import re

        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", raw) if s.strip()]
        target = 5  # sentences per paragraph
        paras = [
            " ".join(sentences[i : i + target])
            for i in range(0, len(sentences), target)
        ]
        split_mode = f"sentence-split x{target}"
    if len(paras) < 50:
        sys.exit(f"too few paragraphs ({len(paras)}) -- need at least 50")
    html = "".join(
        f"<p>{p.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')}</p>"
        for p in paras
    )
    print(f"source: {len(raw):,} chars · {len(paras):,} paragraphs", flush=True)

    app = QApplication(sys.argv)
    store = SegmentStore(html, wait=False, early_cool=False)
    del html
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
    manifest = {
        "segments": [],
        "total_bytes": 0,
        "source_chars": len(raw),
        "split_mode": split_mode,
    }
    for i, seg in enumerate(store.segments):
        data = seg.document().toHtml().encode("utf-8")
        p = os.path.join(CORPUS, f"seg_{i}.html")
        with open(p, "wb") as f:
            f.write(data)
        manifest["segments"].append({"file": f"seg_{i}.html", "bytes": len(data)})
        manifest["total_bytes"] += len(data)
        print(f"seg {i}: {len(data):,} B", flush=True)
    with open(os.path.join(CORPUS, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1)
    print(
        f"total: {manifest['total_bytes']:,} B"
        f" ({manifest['total_bytes'] / (1024 * 1024):.1f} MB) -> {CORPUS}",
        flush=True,
    )
    sys.exit(0)


if __name__ == "__main__":
    main()
