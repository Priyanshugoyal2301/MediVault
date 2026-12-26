"""Fictional typed page-date context regressions; no OCR or holdout replay."""
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace
import pytest
from services.ai_service.ocr.base import DocumentText, PageText
from services.ai_service.adapters.document_parser import RegexDocumentParser

CARD="Test: Magnesium\nResult: 2.1 Unit: mg/dL\nReference range: 1.5-3"
ROW="Sodium 138 mmol/L 130-145"

class Physical:
    def __init__(self,*pages):self.pages=pages;self.calls=0
    def extract_document(self,_,mime):
        self.calls+=1
        return DocumentText(mime,len(self.pages),tuple(PageText(i,"pdf-native",p) for i,p in enumerate(self.pages,1)))
    def extract_text(self,*_):pytest.fail("unexpected fallback")

def parse(*pages):
    b=Physical(*pages)
    rows=RegexDocumentParser(ocr=b).parse_as_legacy(b"fictional","application/pdf")
    assert b.calls==1
    return rows

@pytest.mark.parametrize("header",[
    "Panel: serum electrolytes Test Date: 2025-02-14",
    "Panel: Chemistry | Test date: 2025-02-14",
    "Panel: CBC; Test date: 2025-02-14",
    "Visit A-2 | Test date: 2025-02-14",
    "Visit: B | Test date: 2025-02-14",
    "Test date: 2025-02-14",
])
def test_ordinary_and_explicit_cards_receive_same_page_date(header):
    rows=parse(header+"\n"+ROW+"\n"+CARD)
    assert [r.date_of_test for r in rows]==["2025-02-14"]*2
    assert all(r.date_type=="test" and "same-page" in r.source_provenance for r in rows)
    assert rows[0].source_row==ROW and rows[1].source_row==CARD
    assert all("A-2" not in r.source_provenance for r in rows)

def test_mixed_collection_priority_kept():
    r,=parse("Sample Coll Date: 14/01/2024 08:30 AM    Report Dt: 15/01/2024\n"+ROW)
    assert r.date_of_test=="2024-01-14" and r.date_type=="collection"
    assert "same-page Sample Coll Date" in r.source_provenance

def test_mixed_metadata_date_priority_and_conflict():
    r,=parse("Panel: Chemistry | Collection Date: 2025-02-13 | Test Date: 2025-02-14\n"+ROW)
    assert r.date_of_test=="2025-02-13" and r.date_type=="collection"
    r,=parse("Visit A | Test Date: 2025-02-14 | Test Date: 2025-02-15\n"+ROW)
    assert r.date_of_test is None and r.source_provenance is None

@pytest.mark.parametrize("header",[
    "Panel: arbitrary prose Test Date: 2025-02-14",
    "Panel: CBC Sodium 140 mmol/L Test Date: 2025-02-14",
    "Narrative Visit A | Test Date: 2025-02-14",
    "VisitA | Test Date: 2025-02-14",
    "Visit A Test Date: 2025-02-14",
    "Visit A | Test Date 2025-02-14",
    "Panel: Chemistry Test Date: 03/04-2025",
    "Panel: Chemistry Test Date: 2025-02-30",
    "Panel: CBC Test Date: 2025-02-14 trailing prose",
    "Panel: CBC Report Date: 2025-02-14",
    "Report Date: 2025-02-14","Result Date: 2025-02-14","Printed: 2025-02-14",
    "Issue Date: 2025-02-14","Archive Date: 2025-02-14",
    "Test Date: 2025-02-14\nTest Date: 2025-02-15",
])
def test_ambiguous_or_non_observation_date_stays_null(header):
    rows=parse(header+"\n"+ROW+"\n"+CARD)
    assert len(rows)==2 and all(r.date_of_test is None and r.source_provenance is None for r in rows)

@pytest.mark.parametrize("later",["Visit B | Test Date: 2025-03-01","VisitB | Test Date: 2025-03-01","Visit:","Panel: unknown","Panel: CBC Test Date: 2025-02-14"])
def test_multiple_or_malformed_sections_invalidate_entire_page(later):
    rows=parse("Visit A | Test Date: 2025-02-14\n"+ROW+"\n"+later+"\n"+CARD)
    assert len(rows)==2 and all(r.date_of_test is None for r in rows)

def test_distinct_physical_pages_and_no_header_leak():
    rows=parse("Visit A | Test Date: 2025-02-14\n"+ROW,
               "Visit B | Test Date: 2025-02-15\nSodium 140 mmol/L 130-145\n"+CARD,
               "Urea 20 mg/dL 10-40")
    assert [r.date_of_test for r in rows]==["2025-02-14","2025-02-15","2025-02-15",None]
    assert all(r.value_numeric is not None for r in rows)
    assert not hasattr(rows[0],"page_index")

def test_formfeed_context_boundary_no_cross():
    rows=parse("Test Date: 2025-02-14\n"+ROW+"\f"+CARD)
    assert [r.date_of_test for r in rows]==["2025-02-14",None]
    row,=parse("Cover only\fTest Date: 2025-02-14\n"+ROW)
    assert row.date_of_test is None

def test_explicit_own_dates_override_and_invalid_stays_null():
    rows=parse("Test Date: 2025-02-14\n"+CARD+"\nTest Date: 2025-02-15\n"+ROW+" Test Date: 2025-02-16")
    assert [r.date_of_test for r in rows]==["2025-02-15","2025-02-16"]
    rows=parse("Test Date: 2025-02-14\n"+CARD+"\nTest Date: 2025-02-30")
    assert rows[0].date_of_test is None and rows[0].value_numeric is None
    rows=parse("Test Date: 2025-02-14\n"+ROW+" Test Date: 2025-02-30")
    assert rows[0].date_of_test is None

def test_bare_and_transposed_do_not_inherit():
    rows=parse("Test Date: 2025-02-14\nMagnesium\nResult: 2.1\nUnit: mg/dL\nInterval: 1.5-3\n"
               "Test | Urea\nReading | 22\nUnit | mg/dL\nInterval | 10-40")
    assert len(rows)==2 and all(r.date_of_test is None for r in rows)

def test_true_flat_legacy_non_test_semantic_retained():
    class Flat:
        def extract_text(self,*_):return "Result Date: 2025-02-14\n"+ROW
    row,=RegexDocumentParser(ocr=Flat()).parse_as_legacy(b"fictional","application/pdf")
    assert row.date_of_test=="2025-02-14" and row.date_type=="result"

def test_actual_parse_route_provenance_and_one_sidecar(monkeypatch,tmp_path):
    from cryptography.fernet import Fernet
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from packages.shared_utils.vault_crypto import encrypt_document
    from services.ai_service.routers import parse as route
    key="fictional-key-long-enough-for-internal-test"
    enc=Fernet.generate_key().decode();raw=b"fictional"
    path=tmp_path/"fixture";path.write_bytes(encrypt_document(raw,enc))
    b=Physical("Visit private-token | Test Date: 2025-02-14\n"+CARD,"Urea 18 mg/dL 10-40")
    monkeypatch.setattr(route,"get_product_document_parser",lambda:RegexDocumentParser(ocr=b))
    monkeypatch.setattr(route,"get_quality_checker",lambda:SimpleNamespace(check=lambda *_:SimpleNamespace(ok=True)))
    monkeypatch.setattr(route,"get_normalizer",lambda:SimpleNamespace(normalize_test_name=lambda n:n,normalize_unit=lambda n,u:u))
    app=FastAPI();app.include_router(route.router)
    app.dependency_overrides[route.get_settings]=lambda:SimpleNamespace(internal_service_key=key,storage_root=tmp_path,storage_backend="local",file_encryption_key=enc)
    req=dict(report_id="fictional",owner_id="fictional",storage_path=str(path),mime_type="application/pdf",expected_sha256=sha256(raw).hexdigest())
    with TestClient(app) as client:
        res=client.post("/parse",json=req,headers={"X-Internal-Key":key})
    assert res.status_code==200 and b.calls==1
    payload=res.json()
    assert payload["report_date"] is None and payload["date_of_test"] is None
    a,z=payload["values"]
    assert a["date_of_test"]=="2025-02-14" and z["date_of_test"] is None
    assert "same-page Test Date" in a["source_provenance"] and "private-token" not in a["source_provenance"]
    assert z["source_provenance"]=="Uploaded document; automated extraction requires review"

def test_later_unowned_header_precludes_page_fallback_but_explicit_row_survives():
    rows=parse("Test Date: 2025-02-14\n"+ROW+"\nTest Date: 2025-02-15\n"+CARD+
               "\nUrea 18 mg/dL 10-40 Test Date: 2025-02-16")
    assert [r.date_of_test for r in rows]==[None,None,"2025-02-16"]

def test_malformed_later_header_is_not_reinterpreted():
    rows=parse("Test Date: 2025-02-14\n"+ROW+"\nUnknown card\nTest Date: bad\n"+CARD)
    assert len(rows)==2 and all(r.date_of_test is None for r in rows)

def test_mixed_separator_explicit_own_date_never_falls_back():
    row,=parse("Test Date: 2025-02-14\n"+ROW+" Test Date: 03/04-2025")
    assert row.date_of_test is None

def test_report_only_own_date_not_observation_context():
    row,=parse("Test Date: 2025-02-14\n"+ROW+" Report Date: 2025-02-15")
    assert row.date_of_test is None

@pytest.mark.parametrize("later", [
    "Test  Date: 2025-02-15", "Test\tDate: 2025-02-15",
    "Te\u200bst Date: 2025-02-15", "Vi\u200bsit B | Test Date: 2025-02-15",
    "Pa\u200bnel: Chemistry | Test Date: 2025-02-15", " | Test Date: 2025-02-15",
    "Visit\u00a0B | Test Date: 2025-02-15", "Date of collection: 2025-02-15",
    "Collected on: 2025-02-15", "Performed on: 2025-02-15",
    "Test Dt: 2025-02-15", "PanelCBC | Test Date: 2025-02-15",
])
def test_suspicious_later_headers_negative_only(later):
    rows=parse("Visit A | Test Date: 2025-02-14\n"+ROW+"\n"+later+"\nUrea 20 mg/dL 10-40")
    assert len(rows)==2 and all(row.date_of_test is None and row.source_provenance is None for row in rows)
    rows=parse(later+"\n"+ROW)
    assert len(rows)==1 and rows[0].date_of_test is None

@pytest.mark.parametrize("tail", ["Test Dt", "Date of collection", "Collected on", "Performed on", "Sample Coll Date",
                                 "Issue Date", "Print Date", "Printed on", "Report Dt", "unknown dated note"])
def test_unresolved_own_tail_suppresses_context(tail):
    row,=parse("Test Date: 2025-02-14\n"+ROW+" "+tail+": 2025-02-15")
    assert row.date_of_test is None and row.source_provenance is None
    assert row.value_numeric is None and row.review_reason=="unresolved_numeric_row_tail"

def test_invalid_explicit_own_date_retains_draft_but_not_context():
    row,=parse("Test Date: 2025-02-14\n"+ROW+" Test Date: 03/04-2025")
    assert row.date_of_test is None and row.source_provenance is None
    assert row.value_numeric==Decimal("138") and row.review_reason=="invalid_explicit_observation_date"

def test_overlong_unresolved_tail_cannot_inherit_even_when_reason_changes():
    row,=parse("Test Date: 2025-02-14\n"+ROW+" Test Dt: 2025-02-15 "+"x"*500)
    assert row.date_of_test is None and row.source_provenance is None and row.value_numeric is None
