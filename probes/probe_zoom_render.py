# probe_zoom_render.py - Z-a0 (render: verify BEFORE patching): how do

import sys

from PySide6.QtCore import QRectF
from PySide6.QtGui import (
    QAbstractTextDocumentLayout,
    QColor,
    QKeySequence,
    QPainter,
    QShortcut,
    QTextDocument,
    QTransform,
)
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsScene,
    QGraphicsView,
    QTextBrowser,
    QWidget,
)


class CanvasLike(QWidget):
    """Panel 2: the SegmentedCanvas path -- a plain QWidget drawing a
    QTextDocument via documentLayout().draw() in its paintEvent,
    hosted through scene.addWidget() (proxy widget)."""

    def __init__(self, doc, parent=None):
        super().__init__(parent)
        self._doc = doc
        self.setMinimumSize(420, 700)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(event.rect(), QColor("#FFFFFF"))
        ctx = QAbstractTextDocumentLayout.PaintContext()
        ctx.clip = QRectF(0.0, 0.0, float(self.width()), float(self.height()))
        painter.translate(10.0, 10.0)
        self._doc.documentLayout().draw(painter, ctx)
        painter.end()


class ZoomView(QGraphicsView):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._zoom = 1.0

    def _set_zoom(self, z):
        self._zoom = max(0.5, min(4.0, z))
        self.setTransform(QTransform.fromScale(self._zoom, self._zoom))
        value = self.verticalScrollBar().value()
        top = self.mapToScene(0, 0).y()
        print(
            f"[zoom] {self._zoom:.2f}x · vbar={value}"
            f" · scene_top={top:.1f} · value/z={value / self._zoom:.1f}",
            flush=True,
        )


def main():
    app = QApplication(sys.argv)

    view = ZoomView()
    scene = QGraphicsScene(view)
    view.setScene(scene)
    view.resize(900, 760)

    # Panel 1: the ACTIVE-editor path (QTextBrowser via addWidget).
    browser = QTextBrowser()
    browser.setReadOnly(False)
    browser.setPlainText(
        "PANEL 1 -- proxy QTextBrowser (the active-editor path)\n"
        + "filler paragraph with plain running text\n" * 30
    )
    browser.resize(420, 700)
    scene.addWidget(browser)

    # Panel 2: the canvas path (direct document draw).
    doc = QTextDocument(
        "PANEL 2 -- direct document draw (the canvas path)\n"
        + "filler paragraph with plain running text\n" * 30
    )
    doc.setTextWidth(400.0)
    canvas = CanvasLike(doc)
    proxy2 = scene.addWidget(canvas)
    proxy2.setPos(430.0, 0.0)

    # Application-level shortcuts: work regardless of which embedded
    QShortcut(QKeySequence("Ctrl++"), view, lambda: view._set_zoom(view._zoom * 1.25))
    QShortcut(QKeySequence("Ctrl+="), view, lambda: view._set_zoom(view._zoom * 1.25))
    QShortcut(QKeySequence("Ctrl+-"), view, lambda: view._set_zoom(view._zoom / 1.25))

    view.show()
    view._set_zoom(1.0)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
