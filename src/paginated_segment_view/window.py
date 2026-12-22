# window.py - SegmentedWindow host: scene + scrollbar over the virtual

import time

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QTransform
from PySide6.QtWidgets import QApplication, QGraphicsScene, QGraphicsView

from .canvas import SegmentedCanvas
from .window_editing import WindowEditingMixin
from .window_search import WindowSearchMixin


class SegmentedWindow(
    WindowSearchMixin,
    WindowEditingMixin,
    QGraphicsView,
):
    segmentActivated = Signal(int)  # segment index
    replaceFinished = Signal(int)  # async: async replace_all completion
    zoomChanged = Signal(float)  # Z-a: absolute zoom factor
    findFinished = Signal(bool)  # prefilter: async find completion
    findProgress = Signal(int, int)  # prefilter: segments searched / total
    pageCountChanged = Signal()  # total page count changed (pagination)

    def __init__(self, store, parent=None, cold_window=False):
        super().__init__(parent)
        # automatic cold/warm window (OFF by default - bench and
        # probes build without it; the demo and the cold probes opt in).
        self.cold_window = cold_window
        self._warm_queue = []
        self._warm_timer = None
        self._cold_debounce = None
        self.store = store
        self.scene_ = QGraphicsScene(self)
        self.setScene(self.scene_)
        self.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # Z-a: zoom semantics from the production app (main.py 463-479):
        self._zoom = 1.0
        # protected mode (the app's documentAreaSwap): activation does
        # not unlock the active segment while this is set.
        self._protected = False
        # desk color shared by canvas + scene/view brushes + every
        self._desk_color_obj = QColor("#0f172a")
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.viewport().installEventFilter(self)

        self.canvas = SegmentedCanvas(store)
        self.canvas._controller = self
        self.canvas_proxy = self.scene_.addWidget(self.canvas)
        self.canvas.setFixedSize(int(store.segments[0].page_width), 1000)

        self._active_seg = None
        self._proxies = {}
        # Word-flow group bookkeeping: a whole-document delete retires
        self._group = None
        self._group_undo_pending = False
        self._group_redo_pending = False

        # async: sliced replace_all / group-undo state - mode-independent
        # (both sync-built and fluid-built windows need them).
        self._restore_state = None
        self._restore_timer = None
        # prefilter: async find state (the async skeleton, same contract).
        self._find_state = None
        self._find_timer = None

        # content flow: a segment drained below the refill threshold
        self._flow_state = None
        self._flow_timer = None
        # wordflow paired flow ledger: (target, donor) per moved slice --
        # one Ctrl+Z walks both stacks LIFO, every transferred block returns.
        self._flow_pairs = []
        self._flow_undone = False

        self._bound_segs = set()
        for seg in store.segments:
            self._bind_segment(seg)
        # fluid build: fluid builds add segments AFTER this window exists; their
        if getattr(store, "buildProgress", None) is not None:
            store.buildProgress.connect(self._on_build_progress)

        self._apply_scene_rect()
        self.verticalScrollBar().valueChanged.connect(self._on_scroll)
        QTimer.singleShot(0, self._after_show)

    def set_desk_color(self, color):
        """Desk (space around pages) paint color; the app feeds its"""
        color_obj = QColor(color)
        self._desk_color_obj = color_obj
        self.canvas._desk_color = color_obj
        self.scene_.setBackgroundBrush(QBrush(color_obj))
        self.setBackgroundBrush(QBrush(color_obj))
        for seg in self.store.segments:
            if not self.store.is_cold(seg):
                seg.setDeskColor(color_obj)
        if self._active_seg is not None:
            self._active_seg.setDeskColor(color_obj)
        self.canvas.update()

    def set_protected(self, protected):
        """Protected (read-only) document mode; the app's swap toggle
        routes here. While set, activation keeps the active segment
        read-only and the cross-segment delete shortcuts stand down."""
        self._protected = protected
        if self._active_seg is not None:
            self._active_seg.setReadOnly(protected)

    # --------------------------------------------------- geometry

    @property
    def _step(self):
        s = self.store.segments[0]
        return s.page_height + s.page_spacing

    # --------------------------------------------------- zoom (Z-a)

    def set_zoom(self, z):
        """Z-a: absolute view-transform zoom; scene math untouched --
        seam reads go through mapToScene (the app's pattern)."""
        z = max(0.25, min(float(z), 5.0))
        self._zoom = z
        self.setTransform(QTransform.fromScale(z, z))
        self._sync_canvas_height()
        self._apply_scene_rect()
        self._on_scroll(self.verticalScrollBar().value())
        self.zoomChanged.emit(z)

    def zoom_from_wheel(self, delta):
        """Z-a: the app's zoomFromWheel math (main.py 575-594)."""
        current_scale = self.transform().m11()
        zoom_step = 1.0 + (abs(delta) / 1200.0)
        if delta > 0:
            self.set_zoom(current_scale * zoom_step)
        elif delta < 0:
            self.set_zoom(current_scale / zoom_step)

    def _bind_segment(self, seg):
        """Binds one segment's page signals exactly once (fluid builds
        deliver segments over time; __init__ only saw the first)."""
        if seg in self._bound_segs:
            return
        self._bound_segs.add(seg)
        seg.setOpenLinks(False)
        seg.pageCountChanged.connect(self._pages_changed)
        seg.heightChanged.connect(self._pages_changed)

    def _on_build_progress(self, *_args):
        """Fluid build heartbeat: bind any newly arrived segments and
        refresh the scene rect, so the scroll range grows WITH the
        document instead of staying at segment 0's page count."""
        for seg in self.store.segments:
            self._bind_segment(seg)
        self._apply_scene_rect()
        self._sync_canvas_height()
        self._on_scroll(self.verticalScrollBar().value())

    def _apply_scene_rect(self):
        s = self.store.segments[0]
        total = max(1.0, self.store.total_height())
        # 2a: while a fluid build is running, the scene spans the
        if getattr(self.store, "_plan", None) is not None:
            est = getattr(self.store, "estimated_pages", 0)
            if est:
                step = s.page_height + s.page_spacing
                total = max(total, est * step)
        rect = QRectF(0.0, 0.0, s.page_width, total)
        if self.scene_.sceneRect() != rect:
            self.scene_.setSceneRect(rect)
        # Page-feel for the scrollbar: one page step per key press;
        bar = self.verticalScrollBar()
        # Z-a: scrollbar units are view px - one page key = one page.
        bar.setPageStep(int(self._step * self._zoom))
        bar.setSingleStep(int(self._step * self._zoom / 10))

    def _after_show(self):
        self._sync_canvas_height()
        self._on_scroll(self.verticalScrollBar().value())

    def _sync_canvas_height(self):
        # Two slack pages + PAGE-QUANTIZED proxy (the golden browser's
        vh = self.viewport().height()
        if vh > 0:
            # Z-a: the canvas lives in SCENE units; the viewport
            # covers vh / zoom of them.
            self.canvas.setFixedSize(
                int(self.store.segments[0].page_width),
                int(vh / self._zoom + 2 * self._step),
            )
        self._on_scroll(self.verticalScrollBar().value())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_canvas_height()
        self._on_scroll(self.verticalScrollBar().value())

    def _on_scroll(self, value):
        # Quantized window (golden pattern): the proxy sits one page
        vy = self.mapToScene(0, 0).y()
        step = self._step
        qy = max(0.0, (int(vy // step) - 1) * step)
        self.canvas.set_virtual_y(qy)
        if abs(self.canvas_proxy.pos().y() - qy) >= 1.0:
            self.canvas_proxy.setPos(0.0, qy)
        if self._active_seg is not None:
            self._position_active()
        if self.cold_window:
            self._cold_arm()

    def _cold_arm(self):
        """v2: scrolling ONLY re-arms the rest timer. Warming/cooling
        fire once, 400 ms after the user STOPS -- a scroll storm can
        never stack warms again (three probe runs: 4873/4917/4899 ms,
        deterministic, structural)."""
        from PySide6.QtCore import QTimer

        if self._cold_debounce is None:
            self._cold_debounce = QTimer(self)
            self._cold_debounce.setSingleShot(True)
            self._cold_debounce.setInterval(400)
            self._cold_debounce.timeout.connect(self._cold_rebalance)
        self._cold_debounce.start()

    def _cold_rebalance(self):
        """One-shot temperature balance after rest: warm the visible
        span (+neighbors), then cool everything outside -- one segment
        per timer slice each."""
        store = self.store
        if getattr(store, "_plan", None) is not None:
            # Early-cool relaxation: a fluid build with early_cool may
            if not getattr(store, "_early_cool", False):
                return
            # Z-a: scene window via mapToScene (view px != scene px).
            scene_top = self.mapToScene(0, 0).y()
            scene_bottom = self.mapToScene(0, self.viewport().height()).y()
            seg_a, _ = store.page_at(max(0, int(scene_top / self._step)))
            seg_b, _ = store.page_at(max(0, int(scene_bottom / self._step)))
            if seg_a is None:
                seg_a = store.segments[0]
            if seg_b is None:
                seg_b = store.segments[-1]
            i_a = store.segments.index(seg_a)
            i_b = store.segments.index(seg_b)
            for seg in store.segments[
                max(0, i_a - 1) : min(len(store.segments), i_b + 2)
            ]:
                if store.is_cold(seg) and seg not in self._warm_queue:
                    self._warm_queue.append(seg)
            if self._warm_queue:
                if self._warm_timer is None:
                    from PySide6.QtCore import QTimer

                    self._warm_timer = QTimer(self)
                    self._warm_timer.setInterval(0)
                    self._warm_timer.timeout.connect(self._warm_slice)
                if not self._warm_timer.isActive():
                    self._warm_timer.start()
            # Re-arm: without this the debounce never fires again (no
            self._cold_arm()
            return

        if getattr(self, "_group_undo_pending", False) or getattr(
            self, "_group_redo_pending", False
        ):
            return
        # fix (probe run-1: total 3,033 -> 2,276): the INITIAL
        for s in store.segments:
            if (
                getattr(s, "_scan_dirty", False)
                or getattr(s, "_scan_state", None) is not None
            ):
                self._cold_arm()
                return
        from PySide6.QtCore import QTimer

        # Z-a: scene window via mapToScene (view px != scene px).
        scene_top = self.mapToScene(0, 0).y()
        scene_bottom = self.mapToScene(0, self.viewport().height()).y()
        seg_a, _ = store.page_at(max(0, int(scene_top / self._step)))
        seg_b, _ = store.page_at(max(0, int(scene_bottom / self._step)))
        if seg_a is None:
            seg_a = store.segments[0]
        if seg_b is None:
            seg_b = store.segments[-1]
        i_a = store.segments.index(seg_a)
        i_b = store.segments.index(seg_b)
        keep = set(store.segments[max(0, i_a - 1) : min(len(store.segments), i_b + 2)])

        self._keep_warm = keep
        for seg in keep:
            if store.is_cold(seg) and seg not in self._warm_queue:
                self._warm_queue.append(seg)
        if self._warm_queue:
            if self._warm_timer is None:
                self._warm_timer = QTimer(self)
                self._warm_timer.setInterval(0)
                self._warm_timer.timeout.connect(self._warm_slice)
            if not self._warm_timer.isActive():
                self._warm_timer.start()
        self._cool_outside()

    def _warm_slice(self):
        if not self._warm_queue:
            self._warm_timer.stop()
            self.canvas.update()
            return
        seg = self._warm_queue.pop(0)
        if seg in self.store.segments and self.store.is_cold(seg):
            self.store.warm(seg)
            # bounded settle: the scan publishes in the background; the
            # next slice continues if this one ran out (no unbounded loop)
            deadline = time.perf_counter() + 1.0
            while time.perf_counter() < deadline:
                QApplication.processEvents()
                if (
                    not getattr(seg, "_scan_dirty", False)
                    and getattr(seg, "_scan_state", None) is None
                ):
                    break
                time.sleep(0.01)
        self.canvas.update()

    def _cool_outside(self):
        store = self.store
        keep = getattr(self, "_keep_warm", set())
        if getattr(self, "_group_undo_pending", False) or getattr(
            self, "_group_redo_pending", False
        ):
            return
        if getattr(store, "_plan", None) is not None:
            return
        # ONE cool per call (~75-90 ms measured); chains via zero timer.
        from PySide6.QtCore import QTimer

        for seg in list(store.segments):
            if seg in keep or seg is self._active_seg:
                continue
            if store.is_cold(seg):
                continue
            if store.cool(seg):
                self._apply_scene_rect()
                QTimer.singleShot(0, self._cool_outside)
                return
            # refused: skip it this round, keep scanning
        return

    def ensureCursorVisible(self, *_args):
        """Host-level caret following for the ACTIVE segment."""
        seg = self._active_seg
        if seg is None:
            return
        step = self._step
        base = self.store.first_page_of(seg)
        cr = seg.cursorRect()
        doc_y = cr.y() + seg.verticalScrollBar().value()
        breaks = seg._page_breaks
        if len(breaks) < 2:
            return
        j = len(breaks) - 2
        for bi in range(len(breaks) - 1):
            if breaks[bi] <= doc_y < breaks[bi + 1]:
                j = bi
                break
        scene_y = (base + j) * step + (doc_y - breaks[j]) + seg.margin
        # Z-a: scene window via mapToScene; write back as a relative
        # delta in view px (carries any anchor offset).
        vy = self.mapToScene(0, 0).y()
        vh = self.mapToScene(0, self.viewport().height()).y() - vy
        if scene_y < vy + 40 or scene_y > vy + vh - 40:
            target = max(0.0, scene_y - vh / 2.0)
            bar = self.verticalScrollBar()
            bar.setValue(int(bar.value() + (target - vy) * self._zoom))

    def ensureVisible(self, rect, xmargin=50, ymargin=50):
        """Redirects the golden editor's caret-following (it calls
        view.ensureVisible with segment-local scene math) into our
        global-page scroll math -- see ensureCursorVisible."""
        self.ensureCursorVisible()

    def _pages_changed(self, *_args):
        self._apply_scene_rect()
        self.canvas.update()
        if self._active_seg is not None:
            self._position_active()
        self.pageCountChanged.emit()

    def _position_active(self):
        """Syncs the active segment's window/proxy to the global scroll."""
        seg = self._active_seg
        if seg is None:
            return
        step = self._step
        base = self.store.first_page_of(seg)
        vy = self.mapToScene(0, 0).y()  # Z-a: scene truth, not view px
        seg_total = seg.get_page_count() * step
        win_h = float(seg.height())
        seg_vy = vy - base * step
        seg_vy = max(0.0, min(seg_vy, max(0.0, seg_total - win_h)))
        seg.set_virtual_y(seg_vy)
        self._proxies[seg].setPos(0.0, base * step + seg_vy)

    # ------------------------------------------------ activation

    def activate_at(self, x, y):
        """Click on the canvas -> global page -> activate its segment."""
        step = self._step
        page = int((y + self.canvas._virtual_y) / step)
        page = max(0, min(page, self.store.total_pages() - 1))
        self.activate_page(page, x, y)

    def activate_page(self, page, x=None, y=None):
        """Activates the segment owning a global page. x/y (canvas
        coords) place the caret at the click point; None skips caret
        placement (probe sets the cursor itself)."""
        seg, page_in_seg = self.store.page_at(page)
        if seg is None:
            return
        # guard: a cold segment must return from the cache BEFORE
        if self.store.is_cold(seg):
            self.store.warm(seg)
            self._settle_segment_scan(seg)
            self.canvas.update()
        old = self._active_seg
        if old is not None and old is not seg:
            old.setReadOnly(True)
            proxy = self._proxies.get(old)
            if proxy is not None:
                proxy.hide()
        if seg is not old:
            self._active_seg = seg
            if not self._protected:
                seg.setReadOnly(False)
            seg.setDeskColor(self._desk_color_obj)
            seg.document().setUndoRedoEnabled(
                True
            )  # QTextBrowser ships undo OFF (probe D0a); an editable active editor must record undo
            seg._host_view = self
            seg._host_top_margin = 0.0
            proxy = self._proxies.get(seg)
            if proxy is None:
                proxy = self.scene_.addWidget(seg)
                proxy.setZValue(10.0)
                self._proxies[seg] = proxy
            proxy.show()
            seg.installEventFilter(self)  # boundary navigation
            self._position_active()
            self.segmentActivated.emit(self.store.segments.index(seg))
        if x is not None and y is not None:
            self._place_cursor(seg, page, page_in_seg, x, y)
        seg.setFocus()

    def _place_cursor(self, seg, page, page_in_seg, x, y):
        step = self._step
        # belt+suspenders: if the scan timed out the breaks may
        breaks = seg._page_breaks
        if page_in_seg >= len(breaks):
            cursor = seg.textCursor()
            cursor.setPosition(0)
            seg.setTextCursor(cursor)
            return
        y_in_page = (y + self.canvas._virtual_y) - page * step
        doc_y = breaks[page_in_seg] + (y_in_page - seg.margin)
        x_doc = x - seg.margin
        cursor = seg._cursor_for_doc_point(max(0.0, x_doc), max(0.0, doc_y))
        if cursor is not None:
            seg.setTextCursor(cursor)

    def _settle_segment_scan(self, seg, timeout=1.5):
        """bounded wait for ONE segment's background scan to
        publish its page breaks (the _warm_slice / pattern: warm()
        returns the document instantly, the page map arrives a moment
        later). Never blocks forever -- on timeout the caller's bounds
        guard degrades instead of raising."""
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            QApplication.processEvents()
            if (
                not getattr(seg, "_scan_dirty", False)
                and getattr(seg, "_scan_state", None) is None
            ):
                return
            time.sleep(0.01)

    # --------------------------------------------- boundary navigation

    def scroll_to_page(self, page):
        step = self._step
        # Z-a: relative delta - scene target is absolute, the
        # scrollbar speaks view px (Z-a0 verdict).
        scene_top = self.mapToScene(0, 0).y()
        target = max(0.0, page * step - 100.0)
        bar = self.verticalScrollBar()
        bar.setValue(int(bar.value() + (target - scene_top) * self._zoom))
