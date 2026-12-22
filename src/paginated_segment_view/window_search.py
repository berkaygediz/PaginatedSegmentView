# window_search.py - cross-segment find_next (wrapping) and
# replace_all. Bodies are byte-identical to the single-file era.

import bisect

import paginated_document_view as pdv


class WindowSearchMixin:
    def find_next(self, needle):
        """Next occurrence of needle, searching segments in document
        order and wrapping around. Places the caret on the hit and
        scrolls the global view to its page. Returns True if found."""
        if not needle:
            return False
        n = len(self.store.segments)
        idx = getattr(self, "_find_idx", 0) % n
        pos = getattr(self, "_find_pos", 0)

        for k in range(n):
            i = (idx + k) % n
            seg = self.store.segments[i]
            # cold segments are searched too - warm them first
            if self.store.is_cold(seg):
                self.store.warm(seg)
            start = pos if k == 0 else 0
            cursor = seg.document().find(needle, start)
            if not cursor.isNull():
                self._find_idx = i
                self._find_pos = cursor.position() + 1
                base = self.store.first_page_of(seg)
                # two layers fixed:
                self._settle_segment_scan(seg)
                seg.setTextCursor(cursor)
                doc_y = seg.cursorRect().y() + seg.verticalScrollBar().value()
                j = max(
                    0,
                    min(
                        bisect.bisect_right(seg._page_breaks, doc_y) - 1,
                        seg.get_page_count() - 1,
                    ),
                )
                self.activate_page(base + j)
                self.scroll_to_page(base + j)
                seg.setFocus()
                return True
        return False

    def find_next_async(self, needle):
        """prefilter: async, prefiltered find -- the async replace skeleton"""
        if not needle:
            self.findFinished.emit(False)
            return
        n = max(1, len(self.store.segments))
        self._find_state = {
            "needle": needle,
            "idx": getattr(self, "_find_idx", 0) % n,
            "pos": getattr(self, "_find_pos", 0),
            "k": 0,
        }
        if self._find_timer is None:
            from PySide6.QtCore import QTimer

            self._find_timer = QTimer(self)
            self._find_timer.setInterval(0)
            self._find_timer.timeout.connect(self._find_slice)
        if not self._find_timer.isActive():
            self._find_timer.start()

    def _find_slice(self):
        state = self._find_state
        if state is None:
            self._find_timer.stop()
            return
        segs = self.store.segments
        n = len(segs)
        k = state["k"]
        if k >= n:
            self._find_timer.stop()
            self._find_state = None
            self.findFinished.emit(False)
            return
        i = (state["idx"] + k) % n
        seg = segs[i]
        start = state["pos"] if k == 0 else 0
        needle = state["needle"]
        if self.store.is_cold(seg):
            # prefilter: the taster excludes most cold segments WITHOUT
            # warming - a no-needle search warms NOTHING.
            if not self.store.segment_may_contain(seg, needle):
                state["k"] = k + 1
                self.findProgress.emit(k + 1, n)
                return
            self.store.warm(seg)
        cursor = seg.document().find(needle, start)
        if not cursor.isNull():
            self._find_hit(i, seg, cursor)
            return
        state["k"] = k + 1
        self.findProgress.emit(k + 1, n)

    def _find_hit(self, i, seg, cursor):
        """Lands an async hit: the sync path's block, verbatim
        (settle -> caret -> y-pixel page -> activate -> scroll ->
        focus), plus the timer teardown and the completion signal."""
        self._find_state = None
        self._find_timer.stop()
        self._find_idx = i
        self._find_pos = cursor.position() + 1
        base = self.store.first_page_of(seg)
        self._settle_segment_scan(seg)
        seg.setTextCursor(cursor)
        doc_y = seg.cursorRect().y() + seg.verticalScrollBar().value()
        j = max(
            0,
            min(
                bisect.bisect_right(seg._page_breaks, doc_y) - 1,
                seg.get_page_count() - 1,
            ),
        )
        self.activate_page(base + j)
        self.scroll_to_page(base + j)
        seg.setFocus()
        self.findFinished.emit(True)

    def replace_all(self, needle, replacement):
        """Replace all occurrences across segments.

        Returns the replacement count; cold segments are filtered before warming."""
        count = 0
        for s in self.store.segments:
            # Same guard as the async path. continue is safe
            # here - a plain loop, no trailing finish check to keep.
            if self.store.is_cold(s) and not self.store.segment_may_contain(s, needle):
                continue
            if self.store.is_cold(s):
                self.store.warm(s)
            # Undoable per segment (see _replace_slice).
            s.document().setUndoRedoEnabled(True)
            doc = s.document()
            edit = pdv.QTextCursor(doc)
            edit.beginEditBlock()
            c = doc.find(needle)
            while not c.isNull():
                c.insertText(replacement)
                count += 1
                c = doc.find(needle, c.position())
            edit.endEditBlock()
        return count

    def replace_all_async(self, needle, replacement):
        """Same result as replace_all, sliced on a timer: no UI freeze.
        Returns immediately; a .replaceFinished(count) callback fires
        on the window when done (demo wires it to the status bar)."""
        import bisect  # noqa: F401  (kept: probe parity imports)

        self._replace_state = {
            "needle": needle,
            "repl": replacement,
            "queue": list(self.store.segments),
            "count": 0,
        }
        if getattr(self, "_replace_timer", None) is None:
            from PySide6.QtCore import QTimer

            self._replace_timer = QTimer(self)
            self._replace_timer.setInterval(0)
            self._replace_timer.timeout.connect(self._replace_slice)

        if not self._replace_timer.isActive():
            self._replace_timer.start()

    def _replace_slice(self):
        state = self._replace_state
        if state is None:
            self._replace_timer.stop()
            return
        segs = self.store.segments
        # drain retired (deleted/collapsed) segments from the queue
        while state["queue"] and state["queue"][0] not in segs:
            state["queue"].pop(0)
        # fluid build still running: WAIT for the new segments (the
        # timer keeps ticking; the queue refills when the build ends).
        if getattr(self.store, "_plan", None) is not None:
            if not state["queue"]:
                return  # wait for more segments; do not finish yet
        elif not state["queue"]:
            if not segs:
                self._replace_timer.stop()
                self._replace_state = None
                self.replaceFinished.emit(state["count"])
                return
            state["queue"] = list(segs)

        s = state["queue"].pop(0)
        # The prefilter's second customer. A cold segment the
        skip = self.store.is_cold(s) and not self.store.segment_may_contain(
            s, state["needle"]
        )
        if not skip:
            # replace reaches cold candidates too
            if self.store.is_cold(s):
                self.store.warm(s)
            # Record the edit on the segment's own undo stack.
            s.document().setUndoRedoEnabled(True)
            doc = s.document()
            edit = pdv.QTextCursor(doc)
            edit.beginEditBlock()
            c = doc.find(state["needle"])
            while not c.isNull():
                c.insertText(state["repl"])
                state["count"] += 1
                c = doc.find(state["needle"], c.position())
            edit.endEditBlock()
        # queue empty AND no fluid build pending -> finished. A build in
        # flight keeps the timer alive so late segments get replaced too.
        if not state["queue"] and getattr(self.store, "_plan", None) is None:
            self._replace_timer.stop()
            done = state["count"]
            self._replace_state = None
            self.replaceFinished.emit(done)
