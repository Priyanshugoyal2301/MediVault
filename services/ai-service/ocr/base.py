"""
ai-service/ocr/base.py

OcrBackend Protocol — the OCR engine is swappable behind this interface.
See DEV_LOG [2026-08-08]: Tesseract chosen for privacy; this abstraction
means we can swap to a cloud engine later without touching the parser.
"""

from dataclasses import dataclass
from typing import Literal, Protocol


class OcrBackend(Protocol):
    def extract_text(self, file_bytes: bytes, mime_type: str) -> str:
        """
        Extract plain text from a document.
        - For application/pdf: try native text layer first, fall back to image OCR.
        - For image/* types: OCR directly.
        Returns extracted text as a single string.
        """
        ...



PageSource = Literal["pdf-native", "pdf-raster", "image-frame"]
_PAGE_SOURCES = frozenset({"pdf-native", "pdf-raster", "image-frame"})
_IMAGE_MIMES = frozenset({"image/jpeg", "image/png", "image/tiff", "image/webp"})


@dataclass(frozen=True)
class PageText:
    """Local physical PDF page or decoded image frame; not authenticated provenance."""

    index: int
    source: PageSource
    text: str

    def __post_init__(self) -> None:
        if type(self.index) is not int or not 1 <= self.index <= 40:
            raise ValueError("Unknown or invalid physical page index")
        if type(self.source) is not str or self.source not in _PAGE_SOURCES:
            raise ValueError("Unknown page extraction source")
        if type(self.text) is not str or len(self.text) > 100_000:
            raise ValueError("Invalid page text")


@dataclass(frozen=True)
class DocumentText:
    """One extraction result with exact legacy flat-text projection.

    Empty page strings are evidence of an enumerated physical page/frame,
    not missing pages. Source indicates the decoding path, not page identity
    authentication, OCR confidence, or a claim about printed page numbers.
    """

    mime_type: str
    page_count: int
    pages: tuple[PageText, ...]

    def __post_init__(self) -> None:
        if type(self.mime_type) is not str or (
            self.mime_type != "application/pdf" and self.mime_type not in _IMAGE_MIMES
        ):
            raise ValueError("Unknown page document format")
        if type(self.page_count) is not int or not 1 <= self.page_count <= 40:
            raise ValueError("Unknown or invalid physical page count")
        # The reviewed JPEG decoder accepts JPEG, not MPO: exactly one
        # physical frame. PNG/APNG, WebP and TIFF may contain multiple frames.
        if self.mime_type == "image/jpeg" and self.page_count != 1:
            raise ValueError("JPEG page count disagrees with single-frame format")
        if type(self.pages) is not tuple or len(self.pages) != self.page_count:
            raise ValueError("Page records disagree with physical count")
        chars = 0
        for i, page in enumerate(self.pages, 1):
            if type(page) is not PageText or page.index != i:
                raise ValueError("Page records must be complete, ordered, and contiguous")
            # Revalidate the internals even for an externally constructed
            # sidecar rather than accepting merely the outer dataclass type.
            page.__post_init__()
            if self.mime_type == "application/pdf":
                if page.source not in {"pdf-native", "pdf-raster"}:
                    raise ValueError("Page source disagrees with PDF format")
            elif page.source != "image-frame":
                raise ValueError("Page source disagrees with image format")
            chars += len(page.text) + (i > 1)
            if chars > 100_000:
                raise ValueError("Document exceeds its extracted text budget")

    @property
    def flat_text(self) -> str:
        # Exactly the prior flat-text API projection, even for empty pages
        # or literal form-feeds in the original OCR output.
        return "\n".join(page.text for page in self.pages)


class PageAwareOcrBackend(OcrBackend, Protocol):
    """Optional local interface; callers must not infer pages from flat text."""

    def extract_document(self, file_bytes: bytes, mime_type: str) -> DocumentText:
        ...
