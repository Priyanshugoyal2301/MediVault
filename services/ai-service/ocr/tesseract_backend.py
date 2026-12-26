"""Local Tesseract OCR with per-page and whole-document admission budgets.

Native PDF text is used only for pages without images; scanned and mixed
pages go through local Tesseract. The limits bound accepted work, not hostile
native decoder execution (which still requires isolated-worker controls).
"""

import io
import time

import pdfplumber
import pytesseract
from PIL import Image, ImageOps, UnidentifiedImageError

_TESSERACT_LANG = "eng+hin"
_MIN_NATIVE_TEXT_LENGTH = 50
_MAX_FILE_BYTES = 20 * 1024 * 1024
_MAX_PAGES = 40
_MAX_PAGE_PIXELS = 20_000_000
_MAX_DOCUMENT_PIXELS = 120_000_000
_MAX_TEXT_CHARS = 100_000
_DOCUMENT_SECONDS = 90
_IMAGE_FORMATS = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
    "image/tiff": "TIFF",
    "image/webp": "WEBP",
}


class _DocumentBudget:
    """State belongs to one extraction; never share limits across requests."""

    def __init__(self):
        self.deadline = time.monotonic() + _DOCUMENT_SECONDS
        self.pixels = 0
        self.characters = 0
        self.texts: list[str] = []

    def remaining(self, cap: float = _DOCUMENT_SECONDS) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("Document extraction exceeded its time budget")
        return min(cap, remaining)

    def reserve_raster(self, width: int, height: int) -> None:
        self.remaining()
        pixels = width * height
        if width <= 0 or height <= 0 or pixels > _MAX_PAGE_PIXELS:
            raise ValueError("Page is too large to process safely")
        if self.pixels + pixels > _MAX_DOCUMENT_PIXELS:
            raise ValueError("Document exceeds its total raster budget")
        self.pixels += pixels

    def add_text(self, text: str) -> None:
        self.remaining()
        # Account for the separator added by the final join, too.
        self.characters += len(text) + bool(self.texts)
        if self.characters > _MAX_TEXT_CHARS:
            raise ValueError("Document exceeds its extracted text budget")
        self.texts.append(text)

    def finish(self) -> str:
        self.remaining()
        return "\n".join(self.texts)


class TesseractBackend:
    """Tesseract + pdfplumber OCR backend."""

    def __init__(self):
        from ..core.config import get_settings

        pytesseract.pytesseract.tesseract_cmd = get_settings().tesseract_cmd

    def extract_text(self, file_bytes: bytes, mime_type: str) -> str:
        if not file_bytes or len(file_bytes) > _MAX_FILE_BYTES:
            raise ValueError("Document is empty or exceeds the upload limit")
        budget = _DocumentBudget()
        if mime_type == "application/pdf":
            if not file_bytes.startswith(b"%PDF"):
                raise ValueError("Document does not match the declared format")
            self._extract_pdf(file_bytes, budget)
        elif mime_type in _IMAGE_FORMATS:
            self._extract_image(file_bytes, _IMAGE_FORMATS[mime_type], budget)
        else:
            raise ValueError("Unsupported document format")
        return budget.finish()

    def _read_page(self, image, budget: _DocumentBudget) -> str:
        # The caller must reserve the raster before converting/decoding.
        budget.remaining()
        image = ImageOps.exif_transpose(image).convert("RGB")
        try:
            # Sparse pages often cause orientation analysis to fail; do not
            # silently replace the original orientation on low confidence.
            orientation = pytesseract.image_to_osd(
                image,
                output_type=pytesseract.Output.DICT,
                timeout=budget.remaining(15),
            )
            rotation = orientation.get("rotate", 0)
            if rotation in (90, 180, 270) and orientation.get("orientation_conf", 0) >= 5:
                image = image.rotate(-rotation, expand=True)
        except (pytesseract.TesseractError, RuntimeError):
            pass
        return pytesseract.image_to_string(
            image, lang=_TESSERACT_LANG, timeout=budget.remaining(30)
        )

    def _extract_pdf(self, file_bytes: bytes, budget: _DocumentBudget) -> None:
        import fitz

        with fitz.open(stream=file_bytes, filetype="pdf") as rendered:
            if rendered.page_count > _MAX_PAGES:
                raise ValueError("Split documents longer than 40 pages before uploading")
            if rendered.needs_pass:
                raise ValueError("Password-protected documents are not supported")
            with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
                if len(pdf.pages) != rendered.page_count:
                    raise ValueError("Document page counts disagree")
                for number, page in enumerate(pdf.pages):
                    budget.remaining()
                    native = page.extract_text() or ""
                    if len(native.strip()) >= _MIN_NATIVE_TEXT_LENGTH and not page.images:
                        budget.add_text(native)
                        continue
                    # Reserve the rounded rendering dimensions before get_pixmap.
                    source = rendered[number]
                    bounds = (source.rect * fitz.Matrix(300 / 72, 300 / 72)).irect
                    budget.reserve_raster(bounds.width, bounds.height)
                    pix = source.get_pixmap(dpi=300, colorspace=fitz.csRGB, alpha=False)
                    if pix.width != bounds.width or pix.height != bounds.height:
                        raise ValueError("Rendered page dimensions disagree")
                    with Image.frombytes("RGB", [pix.width, pix.height], pix.samples) as image:
                        budget.add_text(self._read_page(image, budget))

    def _extract_image(
        self, file_bytes: bytes, expected_format: str, budget: _DocumentBudget
    ) -> None:
        try:
            opened = Image.open(io.BytesIO(file_bytes), formats=[expected_format])
        except UnidentifiedImageError:
            raise ValueError("Document does not match the declared format") from None
        with opened as image:
            if image.format != expected_format:
                raise ValueError("Document does not match the declared format")
            frames = getattr(image, "n_frames", 1)
            if frames > _MAX_PAGES:
                raise ValueError("Split images longer than 40 frames before uploading")
            for index in range(frames):
                budget.remaining()
                image.seek(index)
                budget.reserve_raster(image.width, image.height)
                budget.add_text(self._read_page(image, budget))
