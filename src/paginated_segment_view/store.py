# store.py - SegmentStore: splits one html string into ~25k-block

import html
import mmap
import os
import re
import struct
import time

import paginated_document_view as pdv
import zstandard
from PySide6.QtCore import QObject, QTimer, Signal

SEGMENT_BLOCKS = 25_000
BUILD_SLICE_BLOCKS = 10_000
ZSTD_LEVEL = 3
MAGIC = b"SEGDOC4\x00"
MAGIC_LEN = len(MAGIC)
# prefilter taster: strip tags for the normalized scan. Qt's toHtml ALWAYS
_TAG_RE = re.compile(r"<[^>]+>")


def split_streaming_chunks(html, seg_paras):
    """Split html at every seg_paras-th '</p>'. A boundary landing
    inside a <table>...</table> span (cells may contain <p>) extends
    to that table's end -- the string-level twin of the store's
    QTextTable boundary adjustment. Yields (chunk_html, p_count).
    Table crossings are kept inside one chunk."""
    spans = []
    i = html.find("<table")
    while i != -1:
        j = html.find("</table>", i)
        if j == -1:
            break
        spans.append((i, j + len("</table>")))
        i = html.find("<table", j)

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


class SegmentStore:
    """Splits a document into ~25k-block segments at paragraph
    boundaries. A boundary landing inside a table moves to that
    table's end -- tables never straddle segments."""

    def __init__(
        self, blocks_html, segment_blocks=SEGMENT_BLOCKS, wait=True, early_cool=False
    ):
        self.segments = []
        self._plan = None  # (probe, boundaries, seg_index) for fluid mode
        self._build_timer = None
        self.buildProgress = None
        self.buildFinished = None
        # Cold-segment state (primitives only, nobody calls them).
        self._cold = {}
        # Early cooling (user proposal, NOTES 20260926): during a FLUID
        self._early_cool = early_cool
        self._early_keep = {0, 1, 2}
        self._cool_queue = []
        self._early_drain = None
        # SEGDOC4 lazy state: the read-only mapping cold entries read
        # from (set by _load; None for built stores).
        self._mmap = None
        self._mmap_file = None
        self._mmap_path = None
        # SEGDOC4: mmap-backed ranges are zstd frames (set by _load).
        self._zstd = False
        self._build(blocks_html, segment_blocks, wait)

    def _build(self, blocks_html, segment_blocks, wait=True):
        probe = pdv.PaginatedDocumentView()
        probe.setReadOnly(True)
        super(pdv.PaginatedDocumentView, probe).setHtml(blocks_html)
        doc = probe.document()

        boundaries = [0]
        count = 0
        block = doc.begin()
        while block.isValid():
            count += 1
            if count >= segment_blocks:
                boundaries.append(block.position())
                count = 0
            block = block.next()
        # characterCount includes the trailing separator; the final
        boundaries.append(doc.characterCount() - 1)

        table_spans = []
        for frame in doc.rootFrame().childFrames():
            if isinstance(frame, pdv.QTextTable):
                table_spans.append((frame.firstPosition(), frame.lastPosition()))
        adjusted = [boundaries[0]]
        for b in boundaries[1:-1]:
            for t0, t1 in table_spans:
                if t0 <= b <= t1:
                    b = t1 + 1
                    break
            if b > adjusted[-1]:
                adjusted.append(b)
        adjusted.append(doc.characterCount() - 1)

        spans = [
            (adjusted[i], adjusted[i + 1])
            for i in range(len(adjusted) - 1)
            if adjusted[i + 1] > adjusted[i]
        ]
        if not spans:
            del doc, probe
            return

        cursor = pdv.QTextCursor(doc)
        if wait:
            for start, end in spans:
                seg = pdv.PaginatedDocumentView()
                seg.setReadOnly(True)
                cursor.setPosition(start)
                cursor.setPosition(end, pdv.QTextCursor.MoveMode.KeepAnchor)
                # W1a: DIRECT fragment move (Qt's own copy/paste
                dst = pdv.QTextCursor(seg.document())
                dst.insertFragment(cursor.selection())
                seg._host_top_margin = 0.0
                self.segments.append(seg)
            del doc, probe  # free the throwaway split parse
            return

        # ---- fluid build fluid path -----------------------------------------
        self._plan = {
            "probe": probe,
            "doc": doc,
            "cursor": cursor,
            "spans": spans,
            "next": 1,
            "slice": BUILD_SLICE_BLOCKS,
        }

        class _BuildSignals(QObject):
            progress = Signal(int, int)  # segments_done, segments_total
            finished = Signal()

        # 2a: estimated total height for the FULL document (header knows
        est_pages = max(1, round(doc.blockCount() / 33))
        self.estimated_pages = est_pages

        self._build_signals = _BuildSignals()
        self.buildProgress = self._build_signals.progress
        self.buildFinished = self._build_signals.finished
        self._build_total = len(spans)

        # 2b: segment 0 ALSO goes to the background - the constructor
        # returns right after the header; the window opens instantly.
        self._build_one_segment_sliced(spans[0], emit=False)

        self._build_timer = QTimer()
        self._build_timer.setInterval(
            0
        )  # 2c: every event-loop turn (10 ms idle gaps cost ~40% of the measured 75 s)
        self._build_timer.timeout.connect(self._build_slice)
        self._build_timer.start()

    def _build_one_segment_sliced(self, span, emit):
        """Creates the NEXT empty segment and fills its first slice.
        Returns the segment (its cursor stays in _plan['cursor'])."""
        seg = pdv.PaginatedDocumentView()
        seg.setReadOnly(True)
        seg._host_top_margin = 0.0
        self.segments.append(seg)
        self._plan["current"] = seg
        self._plan["dst"] = pdv.QTextCursor(seg.document())
        self._plan["pos"] = span[0]
        self._plan["end"] = span[1]
        if emit:
            self._build_slice(first=True)

    def _build_slice(self, first=False):
        """One ~10k-block fragment move. Slices chain until the segment
        is full, then the next segment starts. Emits buildProgress after
        every slice; buildFinished at the end. Safe to stop: del store
        kills the timer."""
        plan = self._plan
        if plan is None:
            if self._build_timer is not None:
                self._build_timer.stop()
            return
        cursor = plan["cursor"]
        stop = min(plan["end"], plan["pos"] + plan["slice"])
        cursor.setPosition(plan["pos"])
        cursor.setPosition(stop, pdv.QTextCursor.MoveMode.KeepAnchor)
        plan["dst"].insertFragment(cursor.selection())
        plan["pos"] = stop
        if stop >= plan["end"]:
            # segment complete -> start the next one (if any)
            nxt = plan["next"]
            if nxt >= self._build_total:
                # LAST segment: NOT queued - the build ends here and
                self._build_timer.stop()
                del plan["doc"], plan["probe"]
                self._plan = None
                self.buildFinished.emit()
                # E2 field run: the per-tick drain dies with the build
                if self._early_cool and self._cool_queue:
                    self._early_drain = QTimer()
                    self._early_drain.setInterval(100)
                    self._early_drain.timeout.connect(self._drain_early_cool)
                    self._early_drain.start()
                return
            if self._early_cool:
                self._cool_queue.append((len(self.segments) - 1, plan["current"]))
            span = plan["spans"][nxt]
            plan["next"] = nxt + 1
            self._build_one_segment_sliced(span, emit=False)
        # Early-cool drain: ONE queued candidate per tick. cool()'s own
        if self._cool_queue:
            idx, seg = self._cool_queue[0]
            if idx in self._early_keep or self.cool(seg):
                self._cool_queue.pop(0)
        self.buildProgress.emit(len(self.segments), self._build_total)

    def _drain_early_cool(self):
        """Post-build continuation of the early-cool queue: the build
        timer is gone, queued segments still need their scan to settle
        before cool() accepts them. One attempt per tick; an empty
        queue stops the timer."""
        if not self._cool_queue:
            if self._early_drain is not None:
                self._early_drain.stop()
            return
        idx, seg = self._cool_queue[0]
        if idx in self._early_keep or self.cool(seg):
            self._cool_queue.pop(0)

    def total_pages(self):
        total = 0
        for seg in self.segments:
            entry = self._cold.get(id(seg))
            if entry is not None:
                total += entry["pages"]
            else:
                total += seg.get_page_count()
        return total

    def total_height(self):
        step = self.segments[0].page_height + self.segments[0].page_spacing
        return self.total_pages() * step

    def _seg_pages(self, seg):
        """Page count that works for cold AND warm segments."""
        entry = self._cold.get(id(seg))
        if entry is not None:
            return entry["pages"]
        return seg.get_page_count()

    def page_at(self, index):
        """(segment, page_in_segment) for a global page index."""
        base = 0
        for seg in self.segments:
            count = self._seg_pages(seg)
            if index < base + count:
                return seg, index - base
            base += count
        return None, None

    def first_page_of(self, seg):
        """Global page index of a segment's first page."""
        base = 0
        for s in self.segments:
            if s is seg:
                return base
            base += self._seg_pages(s)
        return 0

    def __del__(self):
        # Fluid mode safety: no dangling timer keeps the app alive. The
        try:
            if self._build_timer is not None:
                self._build_timer.stop()
                self._build_timer = None
        except RuntimeError:
            pass
        try:
            if self._early_drain is not None:
                self._early_drain.stop()
                self._early_drain = None
        except RuntimeError:
            pass
        # SEGDOC4: release the read-only mapping (entries reference it
        # implicitly through the store, never directly).
        try:
            if self._mmap is not None:
                self._mmap.close()
                self._mmap = None
        except RuntimeError, OSError, ValueError:
            pass
        try:
            if self._mmap_file is not None:
                self._mmap_file.close()
                self._mmap_file = None
        except RuntimeError, OSError, ValueError:
            pass

    # --------------------------------------------- cold-segment

    def is_cold(self, seg):
        """True when the segment's document is released (html-only)."""
        return id(seg) in self._cold

    def cool(self, seg):
        """Serialize a WARM segment and release its document. The
        segment object STAYS in self.segments (page math and scene
        geometry keep working from the cached counts); only its
        QTextDocument (~97.5 MB measured) is freed. Idempotent."""

        if id(seg) in self._cold:
            return True
        # guard: a pending scan means get_page_count() is a PLACEHOLDER
        if (
            getattr(seg, "_scan_dirty", False)
            or getattr(seg, "_scan_state", None) is not None
        ):
            return False
        # Undo: refuse undo-bearing segments BEFORE serializing. This
        try:
            if seg.document().isUndoAvailable() or seg.document().isRedoAvailable():
                return False  # refuse to cool: undo history must survive
            html = seg.document().toHtml()
            pages = seg.get_page_count()
            blocks = seg.document().blockCount()
        except RuntimeError:
            return False  # document already gone (teardown)

        self._cold[id(seg)] = {
            "html": html,
            "pages": pages,
            "blocks": blocks,
        }
        seg.setReadOnly(True)
        seg.clear()  # releases the document content
        seg.setPlainText("")
        return True

    def _cool_unscanned(self, seg):
        """Cool a segment without waiting for its scan; page counts start as estimates."""
        if id(seg) in self._cold:
            return True
        try:
            if seg.document().isUndoAvailable() or seg.document().isRedoAvailable():
                return False  # undo: undo integrity (empty during build)
            html = seg.document().toHtml()
            blocks = seg.document().blockCount()
        except RuntimeError:
            return False
        self._cold[id(seg)] = {
            "html": html,
            "pages": max(1, round(blocks / 33)),
            "blocks": blocks,
        }
        seg.setReadOnly(True)
        seg.clear()
        seg.setPlainText("")
        return True

    def warm(self, seg):
        """Rebuild a COLD segment's document (~300-550 ms measured,
        fluid-build slice path). Page/block counts are verified against
        the cache; a mismatch raises -- callers gate on probe identity,
        never accept silent drift. SEGDOC4 lazy entries decode their html
        from the store's read-only file mapping HERE -- never at load
        time (that is the whole point of the format)."""
        entry = self._cold.pop(id(seg), None)
        if entry is None:
            return True  # already warm

        html = entry.get("html")
        if html is None:
            mm = self._mmap
            if mm is None:
                raise RuntimeError("lazy cold entry without a live mapping")
            raw = mm[entry["off"] : entry["off"] + entry["ln"]]
            if self._zstd:
                raw = zstandard.decompress(raw)
            html = raw.decode("utf-8")
        # pages are published by the background scan; blocks are live
        super(pdv.PaginatedDocumentView, seg).setHtml(html)
        if seg.document().blockCount() != entry["blocks"]:
            raise RuntimeError(
                f"warm() identity mismatch: blocks "
                f"{seg.document().blockCount()}!={entry['blocks']}"
            )
        return True

    def segment_may_contain(self, seg, needle):
        """Return whether needle may occur in the segment without warming it. False is definitive; True is verified after warming."""
        entry = self._cold.get(id(seg))
        if entry is None:
            return True  # warm: no filter, the caller verifies
        if "html" in entry:
            source = entry["html"]
            if needle in source:
                return True
        else:
            mm = self._mmap
            if mm is None:
                return True  # defensive: no mapping -> cannot taste
            off, ln = entry["off"], entry["ln"]
            raw = mm[off : off + ln]
            if self._zstd:
                raw = zstandard.decompress(raw)
                if needle.encode("utf-8") in raw:
                    return True
            elif mm.find(needle.encode("utf-8"), off, off + ln) != -1:
                return True  # SEGDOC4: zero-copy C-side scan
            source = raw.decode("utf-8")
        # normalized scan: tags out, entities out, fold (the I-dot
        text = html.unescape(_TAG_RE.sub("", source))
        text = text.replace("İ", "i").lower()
        return needle.replace("İ", "i").lower() in text

    # --------------------------------------------- streaming streaming

    @classmethod
    def from_html_streaming(
        cls,
        html,
        segment_paras=SEGMENT_BLOCKS,
        keep=(0, 1, 2),
        on_progress=None,
    ):
        """Build a store from an HTML string without a monolithic parse.

        Returns (store, stats); pages start as estimates and converge as segments warm."""
        store = cls.__new__(cls)
        store.segments = []
        store._plan = None
        store._build_timer = None
        store.buildProgress = None
        store.buildFinished = None
        store._cold = {}
        store._early_cool = True
        store._cool_queue = []
        store._early_drain = None
        store._early_keep = set(keep)
        store._mmap = None
        store._mmap_file = None
        store._mmap_path = None
        store._zstd = False

        stats = {
            "t_first_s": None,
            "wall_s": 0.0,
            "sethtml_ms": [],
            "p_counts": [],
        }
        t0 = time.perf_counter()
        for i, (chunk, p_count) in enumerate(
            split_streaming_chunks(html, segment_paras)
        ):
            seg = pdv.PaginatedDocumentView()
            seg.setReadOnly(True)
            seg._host_top_margin = 0.0
            t1 = time.perf_counter()
            super(pdv.PaginatedDocumentView, seg).setHtml(chunk)
            stats["sethtml_ms"].append((time.perf_counter() - t1) * 1000.0)
            store.segments.append(seg)
            if stats["t_first_s"] is None:
                stats["t_first_s"] = time.perf_counter() - t0
            stats["p_counts"].append(p_count)
            if i not in keep:
                store._cool_unscanned(seg)
            if on_progress is not None:
                on_progress(len(store.segments), i + 1)
        stats["wall_s"] = time.perf_counter() - t0
        return store, stats

    # ---------------------------------------------------- save/load

    def save(self, path):
        """Write the document atomically in SEGDOC4 format (zstd-3 frames plus 16-byte index)."""
        path = os.fspath(path)
        entries = []
        tmp = path + ".segdoc4.tmp"
        with open(tmp, "wb") as f:
            f.write(struct.pack("<8sIQ", MAGIC, len(self.segments), 0))
            for seg in self.segments:
                entry = self._cold.get(id(seg))
                if entry is not None:
                    if "html" in entry:
                        blob = zstandard.compress(
                            entry["html"].encode("utf-8"), ZSTD_LEVEL
                        )
                    elif self._zstd:
                        # verbatim range copy - byte-identity source
                        blob = self._mmap[entry["off"] : entry["off"] + entry["ln"]]
                    else:
                        blob = zstandard.compress(
                            self._mmap[entry["off"] : entry["off"] + entry["ln"]],
                            ZSTD_LEVEL,
                        )
                    blocks = entry["blocks"]
                else:
                    blob = zstandard.compress(
                        seg.document().toHtml().encode("utf-8"), ZSTD_LEVEL
                    )
                    blocks = seg.document().blockCount()
                entries.append((f.tell(), len(blob), blocks))
                f.write(blob)
            index_off = f.tell()
            for off, ln, blocks in entries:
                f.write(struct.pack("<QII", off, ln, blocks))
            f.seek(12)  # magic(8) + count(4) -> the index-offset field
            f.write(struct.pack("<Q", index_off))
        total = index_off + 16 * len(entries)

        same = (
            self._mmap is not None
            and self._mmap_path is not None
            and os.path.normcase(os.path.abspath(path))
            == os.path.normcase(os.path.abspath(self._mmap_path))
        )
        if same:
            # The mapping watches the file os.replace is about to
            # overwrite: close it FIRST (all bytes are already written).
            try:
                self._mmap.close()
            except OSError, ValueError:
                pass
            try:
                self._mmap_file.close()
            except OSError, ValueError:
                pass
            self._mmap = None
            self._mmap_file = None
        os.replace(tmp, path)
        if same:
            # Re-point the mapping at the fresh file and re-patch the
            f2 = open(path, "rb")  # noqa: SIM115 (owned by self._mmap)
            self._mmap = mmap.mmap(f2.fileno(), 0, access=mmap.ACCESS_READ)
            self._mmap_file = f2
            self._mmap_path = path
            self._zstd = True
            for seg, (off, ln, blocks) in zip(self.segments, entries):
                e = self._cold.get(id(seg))
                if e is not None and "html" not in e:
                    e["off"], e["ln"], e["blocks"] = off, ln, blocks
        return total

    @classmethod
    def load(cls, path, segment_blocks=SEGMENT_BLOCKS, early_cool=False):
        """Rebuild a store from a SEGDOC4 container."""
        path = os.fspath(path)
        f = open(path, "rb")  # noqa: SIM115 (ownership: _load)
        magic = f.read(MAGIC_LEN)
        if magic != MAGIC:
            f.close()
            raise ValueError("not a SEGDOC4 file")
        try:
            return cls._load(f, early_cool)
        except Exception:
            f.close()
            raise

    @classmethod
    def _load(cls, f, early_cool):
        """Read the header and index, memory-map the file, and either build
        every segment or leave every entry lazy for a cold open."""
        rest = f.read(12)
        if len(rest) != 12:
            raise ValueError("truncated SEGDOC4 header")
        n, index_off = struct.unpack("<IQ", rest)
        mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        if index_off + 16 * n > mm.size():
            mm.close()
            raise ValueError("corrupt SEGDOC4 index")

        store = cls.__new__(cls)
        store.segments = []
        store._plan = None
        store._build_timer = None
        store.buildProgress = None
        store.buildFinished = None
        store._cold = {}
        store._early_cool = early_cool
        store._cool_queue = []
        store._early_drain = None
        store._early_keep = {0, 1, 2}
        store._mmap = mm
        store._mmap_file = f
        store._mmap_path = f.name
        store._zstd = True

        for i in range(n):
            off, ln, blocks = struct.unpack_from("<QII", mm, index_off + 16 * i)
            if off + ln > index_off:
                raise ValueError("corrupt SEGDOC4 index entry")
            seg = pdv.PaginatedDocumentView()
            seg.setReadOnly(True)
            seg._host_top_margin = 0.0
            store.segments.append(seg)
            if early_cool:
                store._cold[id(seg)] = {
                    "off": off,
                    "ln": ln,
                    "pages": max(1, round(blocks / 33)),
                    "blocks": blocks,
                }
            else:
                raw = zstandard.decompress(mm[off : off + ln])
                super(pdv.PaginatedDocumentView, seg).setHtml(raw.decode("utf-8"))
        if not store.segments:
            raise ValueError("empty SEGDOC4 file")
        if not early_cool:
            mm.close()
            f.close()
            store._mmap = None
            store._mmap_file = None
            store._mmap_path = None
        return store
