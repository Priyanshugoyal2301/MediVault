"""Realistic fictional-document OCR checks and resource-admission regressions."""

import io
import shutil

import fitz
import pytest
from PIL import Image, ImageDraw, ImageFont, ImageFilter

from services.ai_service.ocr import tesseract_backend as ocr


def image_bytes(size=(100, 80), fmt="PNG", **save_options):
    with Image.new("RGB", size, "white") as image:
        buf = io.BytesIO()
        image.save(buf, format=fmt, **save_options)
        return buf.getvalue()


def test_unsupported_or_mismatched_document_types():
    backend = ocr.TesseractBackend()
    png = image_bytes()
    for claimed in ("image/jpeg", "image/tiff", "application/pdf", "image/gif", "text/plain"):
        with pytest.raises(ValueError):
            backend.extract_text(png, claimed)
    with pytest.raises(ValueError):
        backend.extract_text(b"", "image/png")


def test_input_limit_checked_before_parser(monkeypatch):
    monkeypatch.setattr(ocr, "_MAX_FILE_BYTES", 12)
    monkeypatch.setattr(ocr.Image, "open", lambda *_: pytest.fail("unbounded parser call"))
    with pytest.raises(ValueError, match="upload limit"):
        ocr.TesseractBackend().extract_text(b"x" * 13, "image/png")


def test_pixel_limit_checked_before_decode(monkeypatch):
    file = image_bytes()
    monkeypatch.setattr(ocr, "_MAX_PAGE_PIXELS", 7999)
    monkeypatch.setattr(ocr.ImageOps, "exif_transpose", lambda *_: pytest.fail("unsafe decode"))
    with pytest.raises(ValueError, match="too large"):
        ocr.TesseractBackend().extract_text(file, "image/png")


def test_aggregate_budget_counts_each_tiff_frame(monkeypatch):
    with Image.new("RGB", (100, 80), "white") as image, Image.new("RGB", (100, 80), "black") as second:
        buf = io.BytesIO()
        image.save(buf, format="TIFF", save_all=True, append_images=[second])
    called = []
    monkeypatch.setattr(ocr, "_MAX_DOCUMENT_PIXELS", 15_999)
    monkeypatch.setattr(ocr.TesseractBackend, "_read_page", lambda _, page, budget: called.append(page.tell()) or "A")
    with pytest.raises(ValueError, match="raster budget"):
        ocr.TesseractBackend().extract_text(buf.getvalue(), "image/tiff")
    assert called == [0]


def test_text_budget_includes_interpage_separator(monkeypatch):
    monkeypatch.setattr(ocr, "_MAX_TEXT_CHARS", 5)
    budget = ocr._DocumentBudget()
    budget.add_text("abc")
    budget.add_text("d")
    assert budget.finish() == "abc\nd"
    with pytest.raises(ValueError, match="text budget"):
        budget.add_text("")


def test_deadline_stops_before_next_subprocess(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(ocr.time, "monotonic", lambda: now[0])
    budget = ocr._DocumentBudget()
    def osd(*args, **kwargs):
        assert kwargs["timeout"] == 15
        now[0] = 191.0
        return {"rotate": 0}
    monkeypatch.setattr(ocr.pytesseract, "image_to_osd", osd)
    monkeypatch.setattr(ocr.pytesseract, "image_to_string", lambda *a, **kw: pytest.fail("expired subprocess"))
    with Image.new("RGB", (50, 50)) as image:
        with pytest.raises(ValueError, match="time budget"):
            ocr.TesseractBackend()._read_page(image, budget)


def test_pdf_page_limit_prevents_render(monkeypatch):
    with fitz.open() as document:
        document.new_page()
        document.new_page()
        payload = document.tobytes()
    monkeypatch.setattr(ocr, "_MAX_PAGES", 1)
    monkeypatch.setattr(ocr.pdfplumber, "open", lambda *_: pytest.fail("page cap bypassed"))
    with pytest.raises(ValueError, match="40 pages"):
        ocr.TesseractBackend().extract_text(payload, "application/pdf")


def test_pdf_raster_limit_prevents_render(monkeypatch):
    with fitz.open() as document:
        document.new_page(width=1000, height=1000)
        payload = document.tobytes()
    monkeypatch.setattr(ocr, "_MAX_PAGE_PIXELS", 100_000)
    monkeypatch.setattr(fitz.Page, "get_pixmap", lambda *a, **kw: pytest.fail("unsafe rasterization"))
    with pytest.raises(ValueError, match="too large"):
        ocr.TesseractBackend().extract_text(payload, "application/pdf")


def test_native_and_scanned_pdf_processed_in_page_order(monkeypatch):
    with fitz.open() as document:
        cover = document.new_page()
        cover.insert_text((40, 50), "Fictional Medical Centre - patient report for quality assurance only")
        scanned = document.new_page()
        scanned.insert_image(fitz.Rect(20,20,100,100), stream=image_bytes())
        payload = document.tobytes()
    monkeypatch.setattr(ocr.TesseractBackend, "_read_page", lambda *_: "Haemoglobin 13.5 g/dL")
    result = ocr.TesseractBackend().extract_text(payload, "application/pdf")
    assert result.startswith("Fictional Medical Centre")
    assert result.endswith("Haemoglobin 13.5 g/dL")


@pytest.mark.parametrize("variant", ["clean_png", "photo_jpeg", "mixed_pdf"])
def test_actual_english_ocr_fictional_lab_report(monkeypatch, variant):
    if not shutil.which("tesseract"):
        pytest.skip("local Tesseract executable not installed")
    if "eng" not in ocr.pytesseract.get_languages(config=""):
        pytest.skip("English Tesseract language data not installed")
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 34)
    except OSError:
        pytest.skip("fixture font not installed")
    monkeypatch.setattr(ocr, "_TESSERACT_LANG", "eng")
    with Image.new("RGB", (1250, 550), "white") as image:
        draw = ImageDraw.Draw(image)
        for i, line in enumerate((
            "FICTIONAL TRAINING LAB - NOT A PATIENT RECORD",
            "Complete Blood Count | Sample: QA-003",
            "Haemoglobin 13.5 g/dL (12.0 - 16.0)",
            "Platelets 180000 /cumm (150000 - 400000)",
            "For application testing only. No clinical use.",
        )):
            draw.text((35, 30 + i * 82), line, font=font, fill="black")
        file = io.BytesIO()
        if variant == "photo_jpeg":
            # Mild rotation, compression and soft focus imitate phone capture.
            photo = image.rotate(0.7, expand=False, fillcolor="white")
            photo = photo.filter(ImageFilter.GaussianBlur(0.4))
            photo.save(file, "JPEG", quality=65)
            payload, mime = file.getvalue(), "image/jpeg"
        else:
            image.save(file, "PNG")
            payload, mime = file.getvalue(), "image/png"
    if variant == "mixed_pdf":
        with fitz.open() as document:
            page = document.new_page(width=612, height=792)
            page.insert_text((30, 30), "Fictional lab cover sheet. For application testing only, not clinical use.")
            page = document.new_page(width=612, height=792)
            page.insert_image(fitz.Rect(25, 20, 587, 267), stream=payload)
            payload, mime = document.tobytes(), "application/pdf"
    result = ocr.TesseractBackend().extract_text(payload, mime)
    assert "Haemoglobin 13.5" in result
    assert "180000" in result
    assert "QA-003" in result
