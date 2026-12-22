"""Segmented rich-text engine composing PaginatedDocumentView.

Exports SegmentedWindow, SegmentStore, SEGMENT_BLOCKS and the pdv alias."""

__version__ = "1.0.0"

import paginated_document_view as pdv

from .canvas import SegmentedCanvas
from .store import SEGMENT_BLOCKS, SegmentStore
from .window import SegmentedWindow

__all__ = [
    "SEGMENT_BLOCKS",
    "SegmentStore",
    "SegmentedCanvas",
    "SegmentedWindow",
    "__version__",
    "pdv",
]
