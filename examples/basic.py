"""Build, save, load, and inspect a segmented document."""

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from paginated_segment_view import SegmentedWindow, SegmentStore

HTML = "".join(
    f"<p>Paragraph {index} in a segmented document.</p>" for index in range(240)
)


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    store = SegmentStore(HTML, segment_blocks=80)
    print(f"segments: {len(store.segments)}")
    print(f"pages: {store.total_pages()}")

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "example.segdoc4"
        size = store.save(path)
        loaded = SegmentStore.load(path)
        window = SegmentedWindow(loaded)
        print(f"saved bytes: {size}")
        print(f"loaded segments: {len(loaded.segments)}")
        print(f"loaded pages: {loaded.total_pages()}")
        print(f"window type: {type(window).__name__}")
        window.close()
        app.processEvents()
        del window, loaded

    del store
    app.processEvents()


if __name__ == "__main__":
    main()
