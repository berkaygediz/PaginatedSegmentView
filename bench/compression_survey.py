# bench/compression_survey.py - compare compression formats on a toHtml corpus.

import bz2
import gzip
import json
import lzma
import os
import sys
import time

BENCH = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BENCH)

CORPUS = os.path.join(BENCH, "compression_corpus")
PROJECTION_SOURCE_BYTES = 2_827 * 1024 * 1024  # measured 17M-block segdoc4 size


def load_corpus(corpus):
    with open(os.path.join(corpus, "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    segments = []
    for entry in manifest["segments"]:
        with open(os.path.join(corpus, entry["file"]), "rb") as f:
            segments.append(f.read())
    whole = b"".join(segments)
    return manifest, segments, whole


def trial(name, compress, decompress, data):
    t0 = time.perf_counter()
    c = compress(data)
    t_c = time.perf_counter() - t0
    t0 = time.perf_counter()
    d = decompress(c)
    t_d = time.perf_counter() - t0
    assert d == data, f"{name}: bozuk!"
    mb = len(data) / (1024 * 1024)
    print(
        f"{name:<28} {len(c) / (1024 * 1024):>8.1f} MB"
        f"  x{len(data) / len(c):>5.2f}"
        f"  c={mb / t_c:>7.0f} MB/s"
        f"  d={mb / t_d:>7.0f} MB/s",
        flush=True,
    )
    return len(c)


def main():
    corpus = sys.argv[1] if len(sys.argv) > 1 else CORPUS
    synthetic = "compression_corpus_real" not in corpus
    manifest, segments, whole = load_corpus(corpus)
    total = manifest["total_bytes"]
    print(
        f"corpus: {corpus} ({'synthetic filler' if synthetic else 'real text'})",
        flush=True,
    )
    print(
        f"corpus: {total:,} B ({total / (1024 * 1024):.1f} MB)"
        f" · {len(segments)} segments",
        flush=True,
    )
    print("-" * 78, flush=True)

    results = {}

    import zstandard as zstd

    for lvl in (1, 3, 6, 12, 19):
        c = zstd.ZstdCompressor(level=lvl)
        d = zstd.ZstdDecompressor()
        results[f"zstd-{lvl}"] = trial(f"zstd-{lvl}", c.compress, d.decompress, whole)

    results["gzip-6"] = trial(
        "gzip-6",
        lambda b: gzip.compress(b, 6),
        lambda b: gzip.decompress(b),
        whole,
    )
    results["gzip-9"] = trial(
        "gzip-9",
        lambda b: gzip.compress(b, 9),
        lambda b: gzip.decompress(b),
        whole,
    )

    import brotli

    for q in (5, 9, 11):
        results[f"brotli-{q}"] = trial(
            f"brotli-{q}",
            lambda b, q=q: brotli.compress(b, quality=q),
            lambda b: brotli.decompress(b),
            whole,
        )

    results["bz2-9"] = trial(
        "bz2-9",
        lambda b: bz2.compress(b, 9),
        lambda b: bz2.decompress(b),
        whole,
    )
    results["xz-6"] = trial(
        "xz-6",
        lambda b: lzma.compress(b, preset=6),
        lambda b: lzma.decompress(b),
        whole,
    )

    print("-" * 78, flush=True)
    print(
        "PER-BLOCK (segmented architecture, compatible with lazy mmap opening):",
        flush=True,
    )
    z3c = zstd.ZstdCompressor(level=3)
    z3d = zstd.ZstdDecompressor()
    z6c = zstd.ZstdCompressor(level=6)
    z6d = zstd.ZstdDecompressor()
    for label, cctx, dctx in (("zstd-3", z3c, z3d), ("zstd-6", z6c, z6d)):
        t0 = time.perf_counter()
        total_c = 0
        blocks = []
        for seg in segments:
            comp = cctx.compress(seg)
            blocks.append(comp)
            total_c += len(comp)
        t_c = time.perf_counter() - t0
        t0 = time.perf_counter()
        for comp in blocks:
            dctx.decompress(comp)
        t_d = time.perf_counter() - t0
        print(
            f"  {label} per-block: {total_c / (1024 * 1024):.1f} MB"
            f"  x{total / total_c:.2f}"
            f"  (vs whole-corpus {label}:"
            f" {(1 - total_c / results[label]) * 100:+.1f}%)"
            f"  c={total / (1024 * 1024) / t_c:.0f} MB/s"
            f"  d={total / (1024 * 1024) / t_d:.0f} MB/s",
            flush=True,
        )

    print("-" * 78, flush=True)
    if synthetic:
        print(
            "NO PROJECTION: synthetic filler corpus -- ratios must not be"
            " transferred to real documents (only speeds apply).",
            flush=True,
        )
    else:
        print("PROJECTION @17M (linear scaling, ESTIMATE -- real corpus):", flush=True)
        for name in ("zstd-3", "zstd-6", "brotli-9", "gzip-6"):
            if name in results:
                est = results[name] / total * PROJECTION_SOURCE_BYTES
                print(
                    f"  17M (2,827 MB raw) -> {name}: ~{est / (1024**2):.0f} MB",
                    flush=True,
                )
    print("COMPRESSION SURVEY COMPLETE", flush=True)


if __name__ == "__main__":
    main()
