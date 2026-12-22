# demo_segmented.py - interactive demo for PaginatedSegmentView.

import faulthandler
import gc
import os
import sys
import time

import psutil
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QApplication,
    QInputDialog,
    QLabel,
    QMainWindow,
    QToolBar,
)

from paginated_segment_view import SegmentedWindow, SegmentStore

faulthandler.enable()


class DemoWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PaginatedSegmentView -- segmented view")
        self.resize(1100, 850)
        self.view = None
        # one document operation at a time. The settle waits pump
        self._busy = False

        toolbar = QToolBar("Main", self)
        toolbar.setMovable(False)
        self.addToolBar(toolbar)
        toolbar.addAction("Load 100k", lambda: self.load(100_000))
        toolbar.addAction("Load 300k", lambda: self.load(300_000))
        toolbar.addAction("Stream 100k", lambda: self.load_streaming(100_000))
        toolbar.addAction("Stream 300k", lambda: self.load_streaming(300_000))
        toolbar.addAction("Stream 12M", lambda: self.load_streaming(12_000_000))
        # Early cool (user proposal): toggle takes effect on the NEXT
        self._early_cool = True
        early_action = toolbar.addAction("Early cool")
        early_action.setCheckable(True)
        early_action.setChecked(True)
        early_action.toggled.connect(lambda on: setattr(self, "_early_cool", on))
        toolbar.addSeparator()
        toolbar.addAction("Go to page", self.go_to_page)
        toolbar.addAction("Find", self.find_dialog)
        toolbar.addAction("Replace all", self.replace_dialog)
        toolbar.addSeparator()
        toolbar.addAction("Stats", self.stats)
        toolbar.addSeparator()
        toolbar.addAction("Save", self.save_doc)
        toolbar.addAction("Open", self.open_doc)

        # Page/segment indicator: without it the user "loses position"
        self.page_label = QLabel("Page - / -")
        self.statusBar().addPermanentWidget(self.page_label)
        # Z-a: live zoom indicator.
        self.zoom_label = QLabel("100%")
        self.statusBar().addPermanentWidget(self.zoom_label)

        # Freeze watchdog: the event loop normally ticks every 50 ms;
        self._watch_last = time.perf_counter()
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(50)
        self._watchdog.timeout.connect(self._watch_tick)
        self._watchdog.start()

        # context labels, v2: marks history + attribution at freeze
        self._ctx_marks = [(time.perf_counter(), "idle")]

    def _set_ctx(self, ctx):
        """Records a phase change WITH its start time (v2: the [freeze]
        label must name where the blockage BEGAN, not where the loop
        exhaled -- a sync 1.3 s load advanced the old ctx 3 phases)."""
        self._ctx_marks.append((time.perf_counter(), ctx))
        if len(self._ctx_marks) > 64:
            del self._ctx_marks[0]

    def _ctx_during(self, t0, t1):
        """The phase to blame for a freeze spanning [t0, t1]: the FIRST
        phase entered inside the gap (its blocking call runs right after
        the mark), or with no mark inside the gap, the phase that was
        already active (trains/settles attribute to their action)."""
        for ts, c in self._ctx_marks:
            if t0 < ts <= t1:
                return c
        for ts, c in reversed(self._ctx_marks):
            if ts <= t0:
                return c
        return self._ctx_marks[0][1]

    def _watch_tick(self):
        now = time.perf_counter()
        gap_ms = (now - self._watch_last) * 1000.0
        if gap_ms > 250:
            print(
                f"[freeze] {gap_ms:,.0f} ms @ {time.strftime('%H:%M:%S')}"
                f" [ctx:{self._ctx_during(self._watch_last, now)}]",
                flush=True,
            )
        self._watch_last = now

        # cold open: hint only while idle with NO document. The old
        if self.view is None and not self._busy:
            self.statusBar().showMessage(
                "Load a document, click any page, then type.", 15000
            )

    def go_to_page(self):
        from PySide6.QtWidgets import QInputDialog

        # cold open (completion): toolbar actions respect the busy flag.
        if self._busy:
            self.statusBar().showMessage(
                "busy -- one document operation at a time", 3000
            )
            return
        if self.view is None:
            self.statusBar().showMessage("Load a document first", 3000)
            return
        total = self.view.store.total_pages()
        page, ok = QInputDialog.getInt(
            self,
            "Go to page",
            f"Page (1-{total:,}):",
            1,
            1,
            total,
        )
        if ok:
            self._set_ctx(f"goto p{page:,}")
            self.view.scroll_to_page(page - 1)
            self.update_page_info()

    def find_dialog(self):
        # cold open (completion): toolbar actions respect the busy flag.
        if self._busy:
            self.statusBar().showMessage(
                "busy -- one document operation at a time", 3000
            )
            return
        if self.view is None:
            self.statusBar().showMessage("Load a document first", 3000)
            return
        text, ok = QInputDialog.getText(self, "Find", "Find text:")
        if not (ok and text):
            return
        self._set_ctx("find")
        # prefilter: async, prefiltered find - the UI never blocks; the
        # status bar reports progress and the result (with timing).
        self._find_text = text
        self._find_start = time.perf_counter()
        self.view.find_next_async(text)
        self.statusBar().showMessage(f"Searching: {text} ...", 3000)

    def _on_find_done(self, found):
        ms = (time.perf_counter() - self._find_start) * 1000.0
        text = getattr(self, "_find_text", "")
        self.statusBar().showMessage(
            f"{'Found' if found else 'Not found'}: {text} ({ms:.0f} ms)",
            4000,
        )

    def _on_find_progress(self, done, total):
        self.statusBar().showMessage(f"find {done}/{total} ...", 2000)

    def replace_dialog(self):
        # cold open (completion): toolbar actions respect the busy flag.
        if self._busy:
            self.statusBar().showMessage(
                "busy -- one document operation at a time", 3000
            )
            return
        if self.view is None:
            self.statusBar().showMessage("Load a document first", 3000)
            return
        text, ok = QInputDialog.getText(self, "Replace all", "Find text:")
        if not (ok and text):
            return
        repl, ok2 = QInputDialog.getText(self, "Replace all", f"Replace {text!r} with:")
        if not ok2:
            return

        # async: async replace - no freeze; the status bar reports on
        # replaceFinished (bound once at load time, not per click).
        self._repl_start = time.perf_counter()
        self._set_ctx("replace-all")
        self.view.replace_all_async(text, repl)

    def _on_replace_done(self, count):
        ms = (time.perf_counter() - self._repl_start) * 1000.0
        # Return to idle LATER: this callback runs inside the last
        QTimer.singleShot(1500, lambda: self._set_ctx("idle"))
        self.statusBar().showMessage(
            f"Replaced {count:,} occurrences in {ms:.0f} ms", 10000
        )

    def _on_zoom(self, z):
        """Z-a: live zoom indicator in the status bar."""
        self.zoom_label.setText(f"{z * 100:.0f}%")

    def update_page_info(self):
        """Page X / Y + segment, from the viewport CENTER (Z-a: the
        app's mapToScene pattern -- correct at any zoom)."""
        if self.view is None:
            return
        view = self.view
        step = view._step
        viewport_center_y = view.viewport().height() / 2
        scene_y = view.mapToScene(0, int(viewport_center_y)).y()
        current = int(scene_y / step) + 1
        total = view.store.total_pages()
        current = max(1, min(current, total))
        seg, _page_in_seg = view.store.page_at(current - 1)
        seg_idx = view.store.segments.index(seg) if seg is not None else -1
        self.page_label.setText(f"Page {current:,} / {total:,} · segment {seg_idx}")

    def _report_rss(self, tag):
        rss = psutil.Process().memory_info().rss / (1024 * 1024)
        objs = len(gc.get_objects())
        print(f"[rss] {tag}: {rss:,.0f} MB · gc-objects {objs:,}", flush=True)

    def load(self, blocks):
        # one document operation at a time (see __init__).
        if self._busy:
            self.statusBar().showMessage(
                "busy -- one document operation at a time", 3000
            )
            return
        self._busy = True
        try:
            # teardown BEFORE the new build. setCentralWidget() deletes the
            self._set_ctx("build")
            if self.view is not None:
                self.view = None
                self.setCentralWidget(QLabel("building..."))
                QApplication.processEvents()
                gc.collect()
                QApplication.processEvents()
                self._report_rss("old document released")

            self.statusBar().showMessage(
                f"Building {blocks:,} blocks -- UI freezes a few seconds...",
            )
            QApplication.processEvents()
            t0 = time.perf_counter()
            html = "".join(
                f"<p>filler paragraph {i} with plain running text</p>"
                for i in range(blocks)
            )
            store = SegmentStore(html, wait=False, early_cool=self._early_cool)
            del html  # the store keeps the source document, not the string
            build_ms = (time.perf_counter() - t0) * 1000.0

            self.view = SegmentedWindow(store, cold_window=True)
            self.view.segmentActivated.connect(self._on_segment)
            self.view.replaceFinished.connect(self._on_replace_done)
            self.view.verticalScrollBar().valueChanged.connect(self.update_page_info)
            self.view.zoomChanged.connect(self._on_zoom)
            self.view.findFinished.connect(self._on_find_done)
            self.view.findProgress.connect(self._on_find_progress)
            self.setCentralWidget(self.view)

            # fluid build: the store builds in the background; the status bar shows
            t0 = time.perf_counter()
            self._build_done = False
            if store.buildFinished is not None:

                def _on_done():
                    self._build_done = True

                store.buildFinished.connect(_on_done)

                def _on_prog(done, total):
                    self.statusBar().showMessage(
                        f"building segments {done}/{total}"
                        f" · pages={store.total_pages():,}",
                        3000,
                    )

                store.buildProgress.connect(_on_prog)
            else:
                self._build_done = True
            deadline = time.perf_counter() + 300.0
            while time.perf_counter() < deadline:
                QApplication.processEvents()
                if self._build_done and all(
                    not getattr(s, "_scan_dirty", False)
                    and getattr(s, "_scan_state", None) is None
                    for s in store.segments
                ):
                    break
                time.sleep(0.02)
            settle_ms = (time.perf_counter() - t0) * 1000.0
            self._report_rss(f"loaded {blocks:,} blocks")
            self._set_ctx("idle")
            self.statusBar().showMessage(
                f"segments={len(store.segments)} · pages={store.total_pages():,}"
                f" · build {build_ms / 1000.0:.1f} s"
                f" · scans {settle_ms / 1000.0:.1f} s",
                10000,
            )
        finally:
            self._busy = False

    def load_streaming(self, blocks):
        """Streaming build -- no head parse, no source document.
        The build is ONE synchronous block (300k ~5-6 s; slicing is
        backlog): the window opens when the build RETURNS, not at the
        first segment. stats['t_first_s'] is first-segment readiness
        DURING the build, not screen time."""
        if self._busy:
            self.statusBar().showMessage(
                "busy -- one document operation at a time", 3000
            )
            return
        self._busy = True
        try:
            self._set_ctx("stream-build")
            if self.view is not None:
                self.view = None
                self.setCentralWidget(QLabel("streaming..."))
                QApplication.processEvents()
                gc.collect()
                QApplication.processEvents()
                self._report_rss("old document released")

            t0 = time.perf_counter()
            html = "".join(
                f"<p>filler paragraph {i} with plain running text</p>"
                for i in range(blocks)
            )
            from paginated_segment_view import SegmentStore

            store, stats = SegmentStore.from_html_streaming(
                html,
                on_progress=lambda done, total: self.statusBar().showMessage(
                    f"streaming segments {done}/{total}", 100
                ),
            )
            del html  # the store keeps segment html, not this string
            build_s = time.perf_counter() - t0
            print(
                f"[stream] built {blocks:,} blocks in {build_s:.1f} s"
                f" · first-seg {stats['t_first_s']:.2f} s",
                flush=True,
            )

            self.view = SegmentedWindow(store, cold_window=True)
            self.view.segmentActivated.connect(self._on_segment)
            self.view.replaceFinished.connect(self._on_replace_done)
            self.view.verticalScrollBar().valueChanged.connect(self.update_page_info)
            self.view.zoomChanged.connect(self._on_zoom)
            self.setCentralWidget(self.view)

            self._report_rss(f"streamed {blocks:,} blocks")
            self._set_ctx("idle")
            self.statusBar().showMessage(
                f"segments={len(store.segments)} · pages={store.total_pages():,}"
                f" · first-seg {stats['t_first_s']:.2f} s"
                f" · wall {stats['wall_s']:.1f} s"
                f" · peak RAM: see [rss] above",
                10000,
            )
        finally:
            self._busy = False

    def _on_segment(self, index):
        # ctx lands at activation: a click that WARMS a cold segment
        self._set_ctx(f"activate seg{index}")
        self.statusBar().showMessage(
            f"Segment {index} ACTIVE -- click any page to switch, type to edit",
            5000,
        )

    def _settle(self, seg, seconds):
        deadline = time.perf_counter() + seconds
        while time.perf_counter() < deadline:
            QApplication.processEvents()
            if (
                getattr(seg, "_scan_dirty", False)
                or getattr(seg, "_scan_state", None) is not None
            ):
                time.sleep(0.02)
            else:
                return

    def stats(self):
        # cold open (completion): toolbar actions respect the busy flag.
        if self._busy:
            self.statusBar().showMessage(
                "busy -- one document operation at a time", 3000
            )
            return
        if self.view is None:
            self.statusBar().showMessage("Load a document first", 3000)
            return
        store = self.view.store
        print("=== segmented demo stats ===", flush=True)
        print(f"total pages: {store.total_pages():,}", flush=True)
        print(f"segments: {len(store.segments)}", flush=True)
        for i, seg in enumerate(store.segments[:6]):
            active = " <ACTIVE>" if seg is self.view._active_seg else ""
            # a COLD segment's live document is empty ON PURPOSE
            # (cool() cleared it); report the cached counts, not 1/1.
            entry = store._cold.get(id(seg))
            if entry is not None:
                pages, blocks, state = entry["pages"], entry["blocks"], " <COLD>"
            else:
                pages = seg.get_page_count()
                blocks = seg.document().blockCount()
                state = ""
            print(
                f"  seg {i}: pages={pages:,} blocks={blocks:,}{state}{active}",
                flush=True,
            )
        if len(store.segments) > 6:
            print(f"  ... +{len(store.segments) - 6} more", flush=True)
        if self.view._active_seg is not None:
            c = self.view._active_seg.textCursor()
            print(f"active cursor position: {c.position():,}", flush=True)

    def save_doc(self):
        # cold open (completion): toolbar actions respect the busy flag.
        if self._busy:
            self.statusBar().showMessage(
                "busy -- one document operation at a time", 3000
            )
            return
        if self.view is None:
            self.statusBar().showMessage("Load a document first", 3000)
            return
        from PySide6.QtWidgets import QFileDialog

        path, _ = QFileDialog.getSaveFileName(
            self, "Save document", "", "Segmentillion Document (*.segdoc4)"
        )
        if not path:
            return
        if not path.endswith(".segdoc4"):
            path += ".segdoc4"
        self._set_ctx("save")
        t0 = time.perf_counter()
        n = self.view.store.save(path)
        ms = (time.perf_counter() - t0) * 1000.0
        self._set_ctx("idle")
        self.statusBar().showMessage(
            f"Saved {n / (1024 * 1024):.1f} MB in {ms:.0f} ms", 6000
        )

    def open_doc(self):
        from PySide6.QtWidgets import QFileDialog

        if self._busy:
            self.statusBar().showMessage(
                "busy -- one document operation at a time", 3000
            )
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Open document", "", "Segmentillion Document (*.segdoc4)"
        )
        if not path:
            return
        self._busy = True
        try:
            if self.view is not None:
                self._set_ctx("open:teardown")
                t0 = time.perf_counter()
                self.view = None
                self.setCentralWidget(QLabel("loading..."))
                QApplication.processEvents()
                gc.collect()
                QApplication.processEvents()
                self._report_rss("old document released")
                print(
                    f"[open] teardown+gc {(time.perf_counter() - t0) * 1000.0:,.0f} ms",
                    flush=True,
                )
            self._set_ctx("open:load-sync")
            t0 = time.perf_counter()
            # cold open: Open always COLD - the v10.1 big-doc default; the
            store = SegmentStore.load(path, early_cool=True)
            load_ms = (time.perf_counter() - t0) * 1000.0
            size_mb = os.path.getsize(path) / (1024 * 1024)
            print(
                f"[open] SegmentStore.load {load_ms / 1000.0:.2f} s"
                f" · file {size_mb:.1f} MB · segments {len(store.segments)}",
                flush=True,
            )
            self._set_ctx("open:window")
            t0 = time.perf_counter()
            self.view = SegmentedWindow(store, cold_window=True)
            self.view.segmentActivated.connect(self._on_segment)
            self.view.replaceFinished.connect(self._on_replace_done)
            self.view.verticalScrollBar().valueChanged.connect(self.update_page_info)
            self.view.zoomChanged.connect(self._on_zoom)
            self.setCentralWidget(self.view)
            print(
                f"[open] window+central {(time.perf_counter() - t0) * 1000.0:,.0f} ms",
                flush=True,
            )
            self._set_ctx("open:settle")
            t0 = time.perf_counter()
            for seg in store.segments:
                self._settle(seg, 60.0)
            settle_ms = (time.perf_counter() - t0) * 1000.0
            self._set_ctx("idle")
            print(f"[open] settle {settle_ms / 1000.0:.2f} s", flush=True)
            self._report_rss(f"opened {path}")
            self.statusBar().showMessage(
                f"segments={len(store.segments)} · pages={store.total_pages():,}"
                f" · load {load_ms / 1000.0:.1f} s"
                f" · scans {settle_ms / 1000.0:.1f} s",
                10000,
            )
        finally:
            self._busy = False


def _instrument_store():
    """Demo-only field attribution: time SegmentStore.warm/cool so
    the [freeze] band decomposes into warm trains vs. everything else.
    Wraps the methods ONCE; return values and exceptions pass through
    untouched. No file in the package trees is modified."""
    if getattr(SegmentStore, "_demo_timed", False):
        return
    SegmentStore._demo_timed = True
    base_warm = SegmentStore.warm
    base_cool = SegmentStore.cool

    def _idx(store, seg):
        for i, s in enumerate(store.segments):
            if s is seg:
                return i
        return -1

    def timed_warm(self, seg):
        t0 = time.perf_counter()
        try:
            return base_warm(self, seg)
        finally:
            print(
                f"[warm] seg {_idx(self, seg)}"
                f" {(time.perf_counter() - t0) * 1000.0:,.0f} ms"
                f" @ {time.strftime('%H:%M:%S')}",
                flush=True,
            )

    def timed_cool(self, seg):
        t0 = time.perf_counter()
        ok = None
        try:
            ok = base_cool(self, seg)
            return ok
        finally:
            # visibility: a REFUSED cool (undo undo-pin) is a
            state = "COOLED" if ok else "REFUSED"
            print(
                f"[cool] seg {_idx(self, seg)} {state}"
                f" {(time.perf_counter() - t0) * 1000.0:,.0f} ms"
                f" @ {time.strftime('%H:%M:%S')}",
                flush=True,
            )

    SegmentStore.warm = timed_warm
    SegmentStore.cool = timed_cool


def main():
    app = QApplication(sys.argv)
    _instrument_store()
    window = DemoWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
