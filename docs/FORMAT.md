# Segmentillion document format

Segmentillion uses `.segdoc4` for native documents. The format has one file
extension and two content forms selected automatically when opening:

- readable UTF-8 HTML saved by the classic editor for everyday documents;
- the SEGDOC4 segmented container saved by the segmented view for large
  documents.

All multi-byte integers in the binary container are little-endian.

## Readable `.segdoc4`

Ordinary `.segdoc4` files are UTF-8 HTML produced by the classic editor's
`toHtml()`. On open, Segmentillion reads the first 8 bytes. If they match the
SEGDOC4 magic the file is loaded as a segmented container; otherwise it is
decoded as text and loaded into the classic view.

## SEGDOC4 segmented container

SEGDOC4 is written by `SegmentStore.save()` for segmented-view documents.

### Header (20 bytes)

| Offset | Size | Type | Field |
| --- | --- | --- | --- |
| 0 | 8 | `8s` | Magic `SEGDOC4\0` (ASCII `SEGDOC4` plus a NUL byte) |
| 8 | 4 | `uint32` | Segment count `N` |
| 12 | 8 | `uint64` | Index offset (absolute byte offset from file start) |

Packed as `<8sIQ` (20 bytes).

### Payloads

Immediately after the header, starting at byte 20, each segment is stored as
one independent zstd level 3 frame containing the segment's UTF-8 HTML. Frames
are written back-to-back with no separators. Their offsets and lengths are
stored in the index.

### Index (`N` entries, 16 bytes each)

Starting at `index_offset`, after the segment payloads:

| Offset in entry | Size | Type | Field |
| --- | --- | --- | --- |
| 0 | 8 | `uint64` | Frame offset (absolute byte offset) |
| 8 | 4 | `uint32` | Frame length in bytes |
| 12 | 4 | `uint32` | Block count in the segment |

Packed as `<QII` (16 bytes). A well-formed file has size
`index_offset + 16 * N`.

### Write and load behavior

- `save()` writes to `path + ".segdoc4.tmp"` and atomically replaces the target
  with `os.replace`.
- The writer streams one segment at a time: cold segments are compressed from
  cached HTML, mmap-backed entries from a SEGDOC4 source are copied as verbatim
  compressed byte ranges, and warm segments are serialized with `toHtml()`.
- Saving over the currently mapped source closes the read-only mapping first,
  replaces the file, then reopens and updates lazy entry offsets.
- `load(..., early_cool=True)` memory-maps the file and keeps each segment as a
  lazy `(offset, length, blocks)` entry. Nothing is decompressed until the
  segment warms.
- `load(..., early_cool=False)` decodes every frame into fully built warm
  segments and closes the mapping.
- Unmodified cold segments saved back to SEGDOC4 are byte-identical because
  their compressed frame bytes are copied verbatim.
- `total_pages()` uses exact counts for warm/scanned segments and
  `max(1, round(blocks / 33))` as the initial estimate for cold segments; the
  estimate converges as segments warm and scan.
- Invalid magic, truncated headers, out-of-bounds index entries, decompression
  errors, and empty files raise `ValueError` or the underlying zstd/Qt error.
- `save()` and `load()` accept string paths and path-like objects.
