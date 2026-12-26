"""Page-aware extraction boundary: fictional inputs only, no cross-page parsing claims."""

from dataclasses import FrozenInstanceError
import io
import shutil

import fitz
from PIL import Image, ImageDraw, ImageFont
import pytest

from services.ai_service.ocr.base import DocumentText, PageText
from services.ai_service.ocr import tesseract_backend as ocr
from services.ai_service.parsers.report_parser import ReportParser


def image_bytes(image, fmt="PNG", **kwargs):
    buf=io.BytesIO()
    image.save(buf,format=fmt,**kwargs)
    return buf.getvalue()


def simple_png():
    with Image.new("RGB",(200,150),"white") as im:
        return image_bytes(im)


def three_frame_tiff():
    with Image.new("RGB",(200,150),"white") as a, Image.new("RGB",(200,150),"gray") as b, Image.new("RGB",(200,150),"black") as c:
        return image_bytes(a,"TIFF",save_all=True,append_images=[b,c])


def test_page_records_exact_flat_parity_preserve_empty_and_formfeed():
    pages=(PageText(1,"image-frame","raw\ftext\n"),PageText(2,"image-frame",""),PageText(3,"image-frame","last\n"))
    doc=DocumentText("image/tiff",3,pages)
    assert doc.flat_text=="raw\ftext\n\n\nlast\n"
    assert doc.pages[1].text==""
    with pytest.raises(FrozenInstanceError):
        doc.page_count=2
    with pytest.raises(FrozenInstanceError):
        pages[0].text="changed"


@pytest.mark.parametrize("index,source,text",[
    (0,"image-frame","x"),(True,"image-frame","x"),(41,"image-frame","x"),
    (1,"pdf-guessed","x"),(1,"image-frame",None),(1,"image-frame","x"*100_001),
])
def test_invalid_page_metadata_rejected(index,source,text):
    with pytest.raises(ValueError):PageText(index,source,text)


@pytest.mark.parametrize("mime,count,pages",[
    ("image/png",0,()),("image/png",True,(PageText(1,"image-frame",""),)),
    ("image/png",2,(PageText(1,"image-frame",""),)),
    ("image/png",1,[PageText(1,"image-frame","")]),
    ("image/png",2,(PageText(1,"image-frame",""),PageText(1,"image-frame",""))),
    ("image/png",1,(PageText(2,"image-frame",""),)),
    ("application/pdf",1,(PageText(1,"image-frame",""),)),
    ("image/png",1,(PageText(1,"pdf-native",""),)),
    ("image/gif",1,(PageText(1,"image-frame",""),)),
    ("image/tiff",2,(PageText(1,"image-frame","x"*100_000),PageText(2,"image-frame",""))),
])
def test_invalid_document_metadata_rejected(mime,count,pages):
    with pytest.raises(ValueError):DocumentText(mime,count,pages)


def test_tiff_sidecar_counts_frames_and_legacy_uses_same_flat_join(monkeypatch):
    seen=[]
    raw=["first\f\n","","last"]
    def read(_,image,budget):
        seen.append(image.tell())
        return raw[image.tell()]
    monkeypatch.setattr(ocr.TesseractBackend,"_read_page",read)
    backend=ocr.TesseractBackend()
    payload=three_frame_tiff()
    doc=backend.extract_document(payload,"image/tiff")
    assert seen==[0,1,2]  # one invocation per physical frame
    assert doc.pages==tuple(PageText(i+1,"image-frame",t) for i,t in enumerate(raw))
    assert doc.flat_text=="\n".join(raw)
    seen.clear()
    # A separate mocked compatibility operation, never duplicate actual OCR.
    assert backend.extract_text(payload,"image/tiff")==doc.flat_text
    assert seen==[0,1,2]


def test_mixed_pdf_native_empty_raster_and_scanned_physical_order(monkeypatch):
    with fitz.open() as pdf:
        native=pdf.new_page(width=400,height=500)
        native.insert_text((20,25),"Fictional page with substantial native content. Test only.")
        pdf.new_page(width=400,height=500)
        scanned=pdf.new_page(width=400,height=500)
        scanned.insert_image(fitz.Rect(20,20,200,150),stream=simple_png())
        data=pdf.tobytes()
    scan_calls=[]
    def read(_,image,budget):
        scan_calls.append(image.size)
        return "" if len(scan_calls)==1 else "TSH 2.7 uIU/mL\f"
    monkeypatch.setattr(ocr.TesseractBackend,"_read_page",read)
    doc=ocr.TesseractBackend().extract_document(data,"application/pdf")
    assert doc.page_count==3 and len(scan_calls)==2
    assert [p.source for p in doc.pages]==["pdf-native","pdf-raster","pdf-raster"]
    assert "substantial native content" in doc.pages[0].text
    assert doc.pages[1].text==""
    assert doc.pages[2].text=="TSH 2.7 uIU/mL\f"
    assert doc.flat_text==doc.pages[0].text+"\n\nTSH 2.7 uIU/mL\f"


def test_budget_preserves_separator_accounting_and_rejects_missing_provenance(monkeypatch):
    monkeypatch.setattr(ocr,"_MAX_TEXT_CHARS",5)
    budget=ocr._DocumentBudget()
    budget.add_page(1,"image-frame","abc")
    budget.add_page(2,"image-frame","d")
    assert budget.finish_document("image/tiff",2).flat_text=="abc\nd"
    with pytest.raises(ValueError,match="text budget"):
        budget.add_page(3,"image-frame","")
    with pytest.raises(ValueError,match="physical count"):
        budget.finish_document("image/tiff",3)
    missing=ocr._DocumentBudget()
    missing.add_text("old")
    with pytest.raises(ValueError,match="provenance missing"):
        missing.finish_document("image/png",1)


def test_sidecar_path_preserves_frame_and_pixel_budgets(monkeypatch):
    data=three_frame_tiff()
    seen=[]
    monkeypatch.setattr(ocr.TesseractBackend,"_read_page",lambda _,im,b:seen.append(im.tell()) or "")
    monkeypatch.setattr(ocr,"_MAX_DOCUMENT_PIXELS",59_999)
    with pytest.raises(ValueError,match="raster budget"):
        ocr.TesseractBackend().extract_document(data,"image/tiff")
    assert seen==[0]
    seen.clear()
    monkeypatch.setattr(ocr,"_MAX_PAGES",2)
    with pytest.raises(ValueError,match="40 frames"):
        ocr.TesseractBackend().extract_document(data,"image/tiff")
    assert seen==[]


def test_single_parser_request_local_sidecar_no_second_ocr_and_no_row_page_assignment():
    class Fake:
        def __init__(self):self.calls=0
        def extract_document(self,*_):
            self.calls+=1
            return DocumentText("application/pdf",2,(
                PageText(1,"pdf-native","TEST ONLY\nTSH 2.7 uIU/mL"),
                PageText(2,"pdf-raster","")))
        def extract_text(self,*_):
            pytest.fail("second OCR/flat fallback forbidden")
    backend=Fake();parser=ReportParser(backend)
    result=parser.parse_with_pages(b"fixture","application/pdf")
    assert backend.calls==1
    assert result.pages.page_count==2 and result.pages.pages[1].text==""
    assert len(result.values)==1 and result.values[0].test_name=="TSH"
    assert not hasattr(result.values[0],"page_index")
    assert len(parser.parse(b"fixture","application/pdf"))==1 and backend.calls==2
    # No request-specific page metadata cached on the parser.
    assert not hasattr(parser,"last_pages") and not hasattr(parser,"last_document")


def test_legacy_text_only_formfeed_not_inferred_as_physical_pages():
    class Flat:
        def __init__(self):self.calls=0
        def extract_text(self,*_):
            self.calls+=1
            return "TSH 2.7 uIU/mL\fSodium 142 mmol/L"
    backend=Flat()
    result=ReportParser(backend).parse_with_pages(b"fixture","image/png")
    assert backend.calls==1 and result.pages is None
    assert [row.test_name for row in result.values]==["TSH","Sodium"]


@pytest.mark.parametrize("bad", [None, "flat", ["page"], {"pages": []}, DocumentText("image/png",1,(PageText(1,"image-frame","x"),))])
def test_advertised_malformed_sidecar_fails_closed_without_flat_retry(bad):
    class Bad:
        def extract_document(self,*_):return bad
        def extract_text(self,*_):pytest.fail("forbidden flat retry")
    with pytest.raises(ValueError,match="Malformed or mismatched"):
        ReportParser(Bad()).parse_with_pages(b"fixture","application/pdf")


def test_advertised_noncallable_interface_fails_closed():
    class Bad:
        extract_document=None
        def extract_text(self,*_):pytest.fail("forbidden flat retry")
    with pytest.raises(ValueError,match="Malformed page extraction interface"):
        ReportParser(Bad()).parse_with_pages(b"fixture","image/png")


def test_tampered_sidecar_revalidated_before_parsing():
    doc=DocumentText("image/png",1,(PageText(1,"image-frame","TSH 2.7 uIU/mL"),))
    object.__setattr__(doc.pages[0],"index",True)
    class Bad:
        def extract_document(self,*_):return doc
    with pytest.raises(ValueError):
        ReportParser(Bad()).parse_with_pages(b"fixture","image/png")


@pytest.mark.parametrize("kind",["png","mixed_pdf","tiff"])
def test_actual_english_fictional_page_sidecar_single_backend_pass(monkeypatch,kind):
    if not shutil.which("tesseract") or "eng" not in ocr.pytesseract.get_languages(config=""):
        pytest.skip("local English Tesseract unavailable")
    try:
        font=ImageFont.truetype("DejaVuSans.ttf",30)
    except OSError:
        pytest.skip("fictional fixture font unavailable")
    # Test language override only, not the production configuration.
    monkeypatch.setattr(ocr,"_TESSERACT_LANG","eng")
    actual_read=ocr.pytesseract.image_to_string
    calls=[]
    def count(*args,**kwargs):
        calls.append(kwargs["lang"])
        return actual_read(*args,**kwargs)
    monkeypatch.setattr(ocr.pytesseract,"image_to_string",count)
    with Image.new("RGB",(1000,450),"white") as a, Image.new("RGB",(1000,450),"white") as b:
        d=ImageDraw.Draw(a)
        d.text((30,30),"FICTIONAL QA PAGE ALPHA",font=font,fill="black")
        d.text((30,120),"TSH 2.7 uIU/mL",font=font,fill="black")
        d.text((30,210),"NOT A PATIENT RECORD",font=font,fill="black")
        if kind=="png":
            data,mime=image_bytes(a),"image/png"
            expected=["image-frame"];count_expected=1
        elif kind=="tiff":
            data,mime=image_bytes(a,"TIFF",save_all=True,append_images=[b]),"image/tiff"
            expected=["image-frame","image-frame"];count_expected=2
        else:
            with fitz.open() as pdf:
                native=pdf.new_page(width=612,height=792)
                native.insert_text((30,30),"Fictional QA cover page with native text, not a patient record.")
                p=pdf.new_page(width=612,height=792)
                p.insert_image(fitz.Rect(30,30,580,277),stream=image_bytes(a))
                data,mime=pdf.tobytes(),"application/pdf"
            expected=["pdf-native","pdf-raster"];count_expected=1
    result=ReportParser(ocr.TesseractBackend()).parse_with_pages(data,mime)
    doc=result.pages
    assert doc is not None and doc.page_count==len(expected)
    assert [p.source for p in doc.pages]==expected
    assert [p.index for p in doc.pages]==list(range(1,len(expected)+1))
    assert calls==["eng"]*count_expected
    assert doc.flat_text=="\n".join(p.text for p in doc.pages)
    assert any("FICTIONAL QA PAGE ALPHA" in p.text for p in doc.pages)
    if kind=="tiff":
        assert not doc.pages[1].text.strip()



def test_declared_descriptor_attribute_error_cannot_masquerade_as_legacy_backend():
    class Bad:
        @property
        def extract_document(self):
            raise AttributeError("private fictional accessor failure")
        def extract_text(self,*_):
            pytest.fail("declared broken sidecar must never retry flat")
    with pytest.raises(ValueError,match="^Malformed page extraction interface$") as captured:
        ReportParser(Bad()).parse_with_pages(b"fixture","image/png")
    assert "private" not in str(captured.value)


def test_jpeg_single_frame_coherence_preserves_supported_animation_formats():
    records=(PageText(1,"image-frame","a"),PageText(2,"image-frame","b"))
    with pytest.raises(ValueError,match="JPEG page count"):
        DocumentText("image/jpeg",2,records)
    for mime in ("image/png","image/webp","image/tiff"):
        assert DocumentText(mime,2,records).flat_text=="a\nb"
    assert DocumentText("image/jpeg",1,records[:1]).flat_text=="a"
