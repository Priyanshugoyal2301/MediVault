"""Fictional explicit-card regressions, not an OCR benchmark."""
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace
import pytest
from services.ai_service.ocr.base import DocumentText,PageText
from services.ai_service.adapters.document_parser import RegexDocumentParser

class Physical:
    def __init__(self,*pages):
        self.pages=pages
        self.calls=0
    def extract_document(self,_,mime):
        self.calls+=1
        return DocumentText(mime,len(self.pages),tuple(PageText(i,"pdf-native",p) for i,p in enumerate(self.pages,1)))
    def extract_text(self,*args):
        pytest.fail("unexpected fallback")

CARD="Test: Magnesium\nResult: 2.15\nUnit: mg/dL\nReference range: 1.4 - 3.1"
INLINE="Analyte: Ferritin\nResult: 53 Unit: ng/mL\nReference range: 12 - 145"

def parse(*pages):
    b=Physical(*pages)
    result=RegexDocumentParser(ocr=b).parse_as_legacy(b"fictional","application/pdf")
    assert b.calls==1
    return result

@pytest.mark.parametrize("source",[CARD, CARD.replace("\n","\n\n"), CARD.replace("\n","\r\n\r\n"), CARD.replace("Unit:","Units:")])
def test_separately_labeled_card_exact_source(source):
    row,=parse("Test Date: 2025-01-01\n"+source)
    assert row.test_name=="Magnesium" and row.value_numeric==Decimal("2.15")
    assert row.unit=="mg/dL" and row.reference_range_low==Decimal("1.4")
    assert row.reference_range_high==Decimal("3.1") and row.source_row==source
    # New trusted textual page context is a draft candidate date, not verified.
    assert row.date_of_test=="2025-01-01" and row.review_reason is None
    assert "explicit same-page Test Date" in row.source_provenance

def test_compound_fields_and_explicit_block_date():
    source=INLINE+"\n\nTest Date: 2025-03-14"
    row,=parse(source)
    assert row.value_numeric==Decimal("53") and row.unit=="ng/mL"
    assert row.source_row==source and row.date_of_test=="2025-03-14"

def test_independent_cards_and_ordinary_row_order():
    rows=parse(CARD+"\n\n"+INLINE+"\nSodium 141 mmol/L 130-145")
    assert [r.test_name for r in rows]==["Magnesium","Ferritin","Sodium"]
    assert rows[0].source_row==CARD and rows[1].source_row==INLINE

@pytest.mark.parametrize("source",[
    CARD.replace("Test: Magnesium","Magnesium").replace("\nUnit","\n\nUnit"),
    CARD.replace("\nUnit","\n\n\nUnit"),
    CARD.replace("\nUnit","\fUnit"),
    CARD.replace("\nUnit","\nTest: Urea\nUnit"),
    CARD.replace("Reference range:","Unknown:"),
    CARD.replace("\nReference range: 1.4 - 3.1",""),
    CARD.replace("Unit: mg/dL","Unit: mg/dL\nUnit: mmol/L"),
    INLINE+"\n\nUnit: mg/dL",
    INLINE.replace("Unit: ng/mL","Unit: ng/mL Unit: mg/dL"),
    INLINE.replace("Result: 53","Result: 53 Result: 54"),
    CARD.replace("1.4 - 3.1","1.4 - 3.1 Reference range: 2-4"),
    CARD.replace("Test: Magnesium","Test: Magnesium supplement"),
    CARD.replace("2.15","1"*500),
    CARD+"\n\n\nTest Date: 2025-03-14",
    CARD+"\nTest Date: 2025-03-14\n\nTest Date: 2025-03-15",
])
def test_structural_ambiguity_abstains(source):
    assert parse(source)==[]

def test_physical_split_precludes_compound_card():
    assert parse("Test: Ferritin\nResult: 53 Unit: ng/mL","Reference range: 12-145")==[]

@pytest.mark.parametrize("source",[CARD.replace("2.15","1.8 or 2.8"),CARD.replace("mg/dL","missing"),CARD.replace("1.4 - 3.1","(1.4 - 3.1]"),CARD+"\nTest Date: 2025-02-30"])
def test_invalid_typed_fields_preserve_raw(source):
    row,=parse(source)
    assert row.value_numeric is None and row.review_reason is not None and row.source_row==source

def test_malformed_explicit_test_opener_stops_global_date():
    row,=parse("Test: Unknown marker\nTest Date: 2025-04-01\nSodium 140 mmol/L")
    assert row.date_of_test is None and row.value_numeric==Decimal("140")

def test_aliases_literal_and_no_subtype_mapping():
    rows=parse("HCT | 40 | % | 35-45\nGlucose 97 mg/dL 75-105\n"
               "Glucose fasting 97 mg/dL 75-105\nHCT variant 40 % 35-45\n"
               "eAG 100 mg/dL 90-110")
    assert [r.test_name for r in rows]==["Hematocrit","Glucose","eAG (Est. Avg Glucose)"]

def test_conflict_resolver_shared():
    rows=parse("Magnesium 2.0 mg/dL\n"+CARD)
    assert len(rows)==2 and all(r.value_numeric is None and r.review_reason=="conflicting_repeated_measurement" for r in rows)

def test_known_diagnostic_text_not_primary_replay():
    # Known lexical card shape only, literal text regression; no image/OCR or scoring.
    rows=parse("Test: Creatinine\nResult: 0.84\nUnit: mg/dL\nReference range: 0.55 - 1.10")
    assert len(rows)==1 and rows[0].value_numeric==Decimal("0.84")
    assert rows[0].date_of_test is None

def test_actual_route_mock_one_sidecar_call(monkeypatch,tmp_path):
    from cryptography.fernet import Fernet
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from packages.shared_utils.vault_crypto import encrypt_document
    from services.ai_service.routers import parse as route
    key="fictional-internal-service-test-key-long-enough";storage_key=Fernet.generate_key().decode()
    raw=b"fictional encrypted record"
    stored=tmp_path/"fixture.bin";stored.write_bytes(encrypt_document(raw,storage_key))
    backend=Physical(CARD+"\nTest: Ferritin\nResult: 53 Unit: ng/mL","Reference range: 12-145")
    monkeypatch.setattr(route,"get_product_document_parser",lambda:RegexDocumentParser(ocr=backend))
    monkeypatch.setattr(route,"get_quality_checker",lambda:SimpleNamespace(check=lambda *_:SimpleNamespace(ok=True)))
    monkeypatch.setattr(route,"get_normalizer",lambda:SimpleNamespace(normalize_test_name=lambda n:n,normalize_unit=lambda n,u:u))
    app=FastAPI();app.include_router(route.router)
    app.dependency_overrides[route.get_settings]=lambda:SimpleNamespace(internal_service_key=key,storage_root=tmp_path,storage_backend="local",file_encryption_key=storage_key)
    req=dict(report_id="fictional-report",owner_id="fictional-owner",storage_path=str(stored),mime_type="application/pdf",expected_sha256=sha256(raw).hexdigest())
    with TestClient(app) as client:
        response=client.post("/parse",json=req,headers={"X-Internal-Key":key})
    assert response.status_code==200 and backend.calls==1
    row,=response.json()["values"]
    assert row["test_name"]=="Magnesium" and row["source_row"]==CARD and row["date_of_test"] is None

@pytest.mark.parametrize("label", ["Range", "Ref range", "Reference interval", "Ref interval"])
def test_alternative_explicit_range_tail_abstains(label):
    assert parse(INLINE+"\n\n"+label+": 70-90")==[]

@pytest.mark.parametrize("label", ["Date of test", "Observation Date", "Date of observation", "Tested on"])
def test_alternative_explicit_date_tail_abstains(label):
    assert parse(INLINE+"\nTest Date: 2025-02-08\n\n"+label+": 2025-02-09")==[]

def test_competing_guard_does_not_remove_separate_measurement_or_cross_physical_boundary():
    rows=parse(INLINE+"\nGlucose 91 mg/dL 70-99")
    assert [r.test_name for r in rows]==["Ferritin","Glucose"]
    assert len(parse(INLINE,"Range: 70-90"))==1
    assert len(parse(INLINE+"\fRange: 70-90"))==1
    rows=parse(INLINE+"\n"+CARD)
    assert len(rows)==2
