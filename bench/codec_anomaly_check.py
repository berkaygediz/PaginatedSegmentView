# bench/codec_anomaly_check.py - micro-check of two unexpected compression

import brotli
import zstandard as zstd

with open(
    r"bench\compression_corpus\seg_1.html",
    "rb",
) as f:
    DATA = f.read()
print(f"segment: {len(DATA):,} B")
print("zstd level -> bytes:")
for lvl in range(1, 8):
    c = zstd.ZstdCompressor(level=lvl)
    print(f"  L{lvl}: {len(c.compress(DATA)):>9,} B")
print("brotli quality -> bytes:")
for q in (5, 7, 9, 10, 11):
    print(f"  Q{q}: {len(brotli.compress(DATA, quality=q)):>9,} B")
