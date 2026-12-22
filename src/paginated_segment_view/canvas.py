# canvas.py - SegmentedCanvas: read-only painter for ALL segments'

import paginated_document_view as pdv
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget


class SegmentedCanvas(QWidget):
    """Read-only painter for ALL segments' pages in one virtual space
    (the golden per-page pattern, driven by the global page index).
    Clicks are forwarded to the controller for segment activation."""

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self._virtual_y = 0.0
        self._controller = None
        # Desk paint color (drawBackground fill); the app overrides via
        # SegmentedWindow.set_desk_color for theme parity.
        self._desk_color = QColor("#0f172a")
        self.setMinimumWidth(int(store.segments[0].page_width))

    def set_virtual_y(self, y):
        y = max(0.0, float(y))
        if abs(y - self._virtual_y) >= 1.0:
            self._virtual_y = y
            self.update()

    def mousePressEvent(self, event):
        ctrl = getattr(self, "_controller", None)
        if ctrl is not None and event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            ctrl.activate_at(pos.x(), pos.y())
            event.accept()
            return
        event.ignore()

    def paintEvent(self, event):
        store = self.store
        step = store.segments[0].page_height + store.segments[0].page_spacing
        page_h = store.segments[0].page_height
        page_w = store.segments[0].page_width
        margin = store.segments[0].margin
        virtual_y = self._virtual_y
        visible_rect = event.rect()

        painter = QPainter(self)
        painter.fillRect(visible_rect, self._desk_color)

        start_page = max(0, int((visible_rect.top() + virtual_y) / step))
        end_page = min(
            store.total_pages(),
            int((visible_rect.bottom() + virtual_y) / step) + 1,
        )

        for i in range(start_page, end_page):
            y_offset = i * step - virtual_y
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 60))
            painter.drawRect(QRectF(4.0, y_offset + 4.0, page_w, page_h))
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawRect(QRectF(0.0, y_offset, page_w, page_h))

            seg, page_in_seg = store.page_at(i)
            if seg is None:
                continue
            # cold or warming segments show BLANK PAPER (the paper
            if store.is_cold(seg) or getattr(seg, "_scan_pending_wholesale", False):
                continue
            breaks = seg._page_breaks
            if page_in_seg + 1 >= len(breaks):
                continue
            doc_y_start = breaks[page_in_seg]
            doc_y_end = breaks[page_in_seg + 1]
            painter.save()
            painter.setClipRect(
                QRectF(
                    margin,
                    y_offset + margin,
                    seg.content_width,
                    doc_y_end - doc_y_start,
                )
            )
            painter.translate(margin, y_offset + margin - doc_y_start)
            ctx = pdv.QAbstractTextDocumentLayout.PaintContext()
            ctx.palette = seg.palette()
            ctx.clip = QRectF(
                0, doc_y_start, seg.content_width, doc_y_end - doc_y_start
            )
            # Cross-segment selection visibility: a segment holding a
            seg_cursor = seg.textCursor()
            if seg_cursor.hasSelection():
                sel = pdv.QAbstractTextDocumentLayout.Selection()
                sel.cursor = seg_cursor
                fmt = pdv.QTextCharFormat()
                fmt.setBackground(
                    pdv.QBrush(seg.palette().color(pdv.QPalette.ColorRole.Highlight))
                )
                fmt.setForeground(
                    pdv.QBrush(
                        seg.palette().color(pdv.QPalette.ColorRole.HighlightedText)
                    )
                )
                sel.format = fmt
                ctx.selections = [sel]
            seg.document().documentLayout().draw(painter, ctx)
            painter.restore()
        painter.end()
