"""Strict block layouts consume fictional verified physical page records only."""

from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace

import pytest

from services.ai_service.ocr.base import DocumentText, PageText
from services.ai_service.parsers.page_blocks import scan_page_blocks
from services.ai_service.parsers.report_parser import ReportParser


class Physical:
    def __init__(self, *pages):
        self.pages=pages
        self.calls=0
    def extract_document(self, _, mime):
        self.calls+=1
        return DocumentText(mime,len(self.pages),tuple(PageText(i+1,"pdf-native",p) for i,p in enumerate(self.pages)))
    def extract_text(self, *_):
        pytest.fail("second OCR or flat retry forbidden")


def parse(*pages):
    backend=Physical(*pages)
    result=ReportParser(backend).parse_with_pages(b"fictional","application/pdf")
    assert backend.calls==1
    assert result.pages.flat_text=="\n".join(pages)
    return list(result.values)


TRANSPOSED="Test | Iron | Ferritin\nReading | 74 | 48\nUnit | ug/dL | ng/mL\nInterval | 50-160 | 15-150"
VERTICAL="Analyte: Albumin\nResult: 4.2\nUnit: g/dL\nInterval: 3.0-5.0"


def test_transposed_literal_delimiters_exact_source_order_and_no_page_date_guess():
    source=TRANSPOSED.replace("\n","\r\n")
    out=parse("Test Date: 01/04/2025\r\n"+source)
    assert [v.test_name for v in out]==["Iron","Ferritin"]
    assert [v.value_numeric for v in out]==[Decimal("74"),Decimal("48")]
    assert [v.unit for v in out]==["ug/dL","ng/mL"]
    assert [v.reference_range_low for v in out]==[Decimal("50"),Decimal("15")]
    assert all(v.date_of_test is None and v.source_row==source for v in out)
    assert not hasattr(out[0],"source_page")


def test_literal_tab_transposed_and_ordinary_rows_coexist_without_duplicates():
    block=TRANSPOSED.replace(" | ","\t").replace("Iron","Magnesium").replace("74","2.1").replace("ug/dL","mg/dL")
    out=parse("Sodium 142 mmol/L 135-145\n"+block+"\nUrea 31 mg/dL 15-40")
    assert [v.test_name for v in out]==["Sodium","Magnesium","Ferritin","Urea"]
    assert out[1].source_row==block and out[1].value_numeric==Decimal("2.1")


@pytest.mark.parametrize("bad",[
    "Test Iron Ferritin\nReading 74 48\nUnit ug/dL ng/mL\nInterval 50-160 15-150",
    "Test | Iron | Ferritin\nReading | 74\nUnit | ug/dL | ng/mL\nInterval | 50-160 | 15-150",
    "Test | Iron | Ferritin\nReading | | 48\nUnit | ug/dL | ng/mL\nInterval | 50-160 | 15-150",
    "Test | Iron | Serum Iron\nReading | 74 | 48\nUnit | ug/dL | ug/dL\nInterval | 50-160 | 15-150",
    "Test | Iron | Unknown ferritin-like label\nReading | 74 | 48\nUnit | ug/dL | ng/mL\nInterval | 50-160 | 15-150",
    "Test | Iron | Ferritin\nReading\t74\t48\nUnit | ug/dL | ng/mL\nInterval | 50-160 | 15-150",
    TRANSPOSED+"\nUnit | mmol/L | mg/dL",
    TRANSPOSED+"\nUnit: mmol/L",
    TRANSPOSED.replace("\nUnit","\n\nUnit"),
    TRANSPOSED.replace("\nUnit","\fUnit"),
])
def test_ambiguous_transposed_structure_abstains(bad):
    assert parse(bad)==[]


def test_physical_page_split_and_formfeed_do_not_complete_block():
    assert parse("Test | Iron | Ferritin\nReading | 74 | 48",
                 "Unit | ug/dL | ng/mL\nInterval | 50-160 | 15-150")==[]
    assert parse("Analyte: Albumin\nResult: 4.2","Unit: g/dL\nInterval: 3-5")==[]
    assert parse("Analyte: Albumin\nResult: 4.2\fUnit: g/dL\nInterval: 3-5")==[]


def test_legacy_text_only_backend_has_no_block_capability():
    class Flat:
        def extract_text(self,*_):return TRANSPOSED+"\n"+VERTICAL
    result=ReportParser(Flat()).parse_with_pages(b"fictional","application/pdf")
    assert result.pages is None and result.values==()


def test_vertical_literal_labels_and_block_only_date():
    vertical=VERTICAL+"\nTest Date: 2025-02-09"
    out=parse("Collection Date: 2025-01-01\n"+vertical+
              "\nFerritin\nReading: 47\nUnits: ng/mL\nInterval: 14-150")
    assert [v.test_name for v in out]==["Albumin","Ferritin"]
    assert out[0].value_numeric==Decimal("4.2") and out[0].date_of_test=="2025-02-09"
    assert out[0].source_row==vertical
    assert out[1].date_of_test is None and out[1].value_numeric==Decimal("47")


@pytest.mark.parametrize("bad",[
    "Analyte: Albumin\nResult: 4.2\nUnit: g/dL",
    "Analyte: Albumin\nResult: 4.2\nUnit: g/dL\nUnit: mg/dL\nInterval: 3-5",
    VERTICAL+"\nUnit: mg/dL",
    VERTICAL+"\nUnit | mg/dL",
    VERTICAL+"\nTest Date: 2025-02-09\nTest Date: 2025-02-10",
    # Blank gaps remain unsupported for bare unlabeled opener; explicit
    # labeled cards now allow one blank between separately labeled fields.
    VERTICAL.removeprefix("Analyte: ").replace("\nUnit","\n\nUnit"),
    "Analyte: Unknown protein\nResult: 4.2\nUnit: g/dL\nInterval: 3-5",
    "Analyte: Albumin\nResult: "+"1"*500+"\nUnit: g/dL\nInterval: 3-5",
])
def test_invalid_vertical_structure_or_overlong_source_abstains(bad):
    assert parse(bad)==[]


@pytest.mark.parametrize("bad",[
    TRANSPOSED.replace("74","7,400"),
    TRANSPOSED.replace("ug/dL","NA"),
    TRANSPOSED.replace("50-160","(50-160]"),
    TRANSPOSED.replace("74","7×10^3"),
])
def test_ambiguous_block_cells_clear_all_numeric_values(bad):
    rows=parse(bad)
    assert len(rows)==2
    assert all(v.value_numeric is None and v.review_reason=="ambiguous_block_cells" and v.source_row==bad for v in rows)


def test_invalid_explicit_block_date_preserves_unknown_and_raw_value():
    source=VERTICAL+"\nTest Date: 31/02/2025"
    row,=parse(source)
    assert row.date_of_test is None and row.value_numeric is None
    assert row.value_text=="4.2" and row.review_reason=="invalid_explicit_block_date"


def test_same_page_ledger_and_block_and_page_boundary_reset():
    header="Measurement Test date Result Unit Interval\n"
    rows=parse(header+"Urea 2025-02-01 31 mg/dL 15-44\nEnd of table\n"+VERTICAL,
               "Urea 2025-02-02 32 mg/dL 15-44\n"+header+"Urea 2025-02-03 33 mg/dL 15-44")
    assert [r.test_name for r in rows]==["Urea","Albumin","Urea"]
    assert [r.date_of_test for r in rows]==["2025-02-01",None,"2025-02-03"]


def test_cross_layout_conflicts_all_unresolved_single_shared_pass():
    rows=parse("Albumin 4.1 g/dL 3.0-5.0\n"+VERTICAL)
    assert len(rows)==2
    assert [r.value_text for r in rows]==["4.1","4.2"]
    assert all(r.value_numeric is None and r.review_reason=="conflicting_repeated_measurement" for r in rows)


def test_invalid_block_does_not_drop_independent_horizontal_row():
    bad="Analyte: Albumin\nResult: 4.2\nUnit: g/dL\nUrea 31 mg/dL 15-44"
    rows=parse(bad)
    assert [r.test_name for r in rows]==["Urea"] and rows[0].value_numeric==Decimal("31")


def test_scan_requires_actual_page_type_not_flat_string():
    with pytest.raises(ValueError):
        scan_page_blocks(TRANSPOSED)


def test_product_parse_route_page_stub_one_extraction_and_cross_page_abstain(monkeypatch,tmp_path):
    from cryptography.fernet import Fernet
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from packages.shared_utils.vault_crypto import encrypt_document
    from services.ai_service.adapters.document_parser import RegexDocumentParser
    from services.ai_service.routers import parse as route
    key="fictional-internal-service-test-key-long-enough"
    storage_key=Fernet.generate_key().decode()
    raw=b"fictional encrypted fixture bytes"
    stored=tmp_path/"fixture.bin"
    stored.write_bytes(encrypt_document(raw,storage_key))
    backend=Physical(TRANSPOSED+"\nAnalyte: Albumin\nResult: 4.2",
                    "Unit: g/dL\nInterval: 3-5")
    parser=RegexDocumentParser(ocr=backend)
    monkeypatch.setattr(route,"get_product_document_parser",lambda:parser)
    monkeypatch.setattr(route,"get_quality_checker",lambda:SimpleNamespace(check=lambda *_:SimpleNamespace(ok=True)))
    monkeypatch.setattr(route,"get_normalizer",lambda:SimpleNamespace(normalize_test_name=lambda n:n,normalize_unit=lambda n,u:u))
    app=FastAPI();app.include_router(route.router)
    app.dependency_overrides[route.get_settings]=lambda:SimpleNamespace(
        internal_service_key=key,storage_root=tmp_path,storage_backend="local",file_encryption_key=storage_key)
    req=dict(report_id="fictional-report",owner_id="fictional-owner",storage_path=str(stored),
             mime_type="application/pdf",expected_sha256=sha256(raw).hexdigest())
    with TestClient(app) as client:
        assert client.post("/parse",json=req).status_code==401
        response=client.post("/parse",json=req,headers={"X-Internal-Key":key})
    assert response.status_code==200
    rows=response.json()["values"]
    assert [row["test_name"] for row in rows]==["Iron","Ferritin"]
    assert [row["value_numeric"] for row in rows]==[74,48]
    assert all(row["source_row"]==TRANSPOSED and row["date_of_test"] is None for row in rows)
    assert response.json()["report_date"] is None
    assert backend.calls==1


def test_explicit_block_local_date_never_inherits_to_ordinary_row():
    rows=parse(VERTICAL+"\nTest Date: 2025-02-09\nUrea 31 mg/dL 15-44")
    assert [r.date_of_test for r in rows]==["2025-02-09",None]


@pytest.mark.parametrize("bad",[
    "Analyte: Albumin\nResult: 4.2\nTest Date: 2025-02-09",
    "Test | Iron | Ferritin\nReading | 74\nTest Date: 2025-02-09",
    "Test Iron Ferritin\nReading 74 48\nTest Date: 2025-02-09",
])
def test_malformed_block_local_date_does_not_leak_into_header(bad):
    row,=parse(bad+"\nUrea 31 mg/dL 15-44")
    assert row.test_name=="Urea" and row.date_of_test is None


def test_explicit_global_header_before_block_stays_for_ordinary_only():
    rows=parse("Test Date: 2025-01-01\n"+VERTICAL+
               "\nTest Date: 2025-02-09\nUrea 31 mg/dL 15-44")
    assert [r.date_of_test for r in rows]==["2025-02-09","2025-01-01"]


@pytest.mark.parametrize("bad",[
    "Creatinine Clearance\nResult: 89\nUnit: mL/min\nInterval: 1-100\nTest Date: 2024-09-23",
    "Unknown marker\nResult: 89\nUnits: mL/min\nInterval: 1-100\nTest Date: 2024-09-23",
    "Test Unknown marker\nReading 89\nUnit mL/min\nInterval 1-100\nTest Date: 2024-09-23",
    "Unknown marker\nReading | 89\nUnit | mL/min\nInterval | 1-100\nTest Date: 2024-09-23",
])
def test_unknown_or_malformed_block_fields_stop_document_date_fallback(bad):
    row,=parse(bad+"\nSodium 141 mmol/L")
    assert row.test_name=="Sodium" and row.date_of_test is None
    assert row.value_numeric==Decimal("141")


def test_split_unknown_block_has_no_later_global_date_leak():
    row,=parse("Creatinine Clearance\nResult: 89","Unit: mL/min\nInterval: 1-100\nTest Date: 2024-09-23\nSodium 141 mmol/L")
    assert row.test_name=="Sodium" and row.date_of_test is None


def test_valid_earlier_result_date_header_is_not_mistaken_for_block_field():
    row,=parse("Result Date: 2024-09-22\nUnknown marker\nResult: 89\nTest Date: 2024-09-23\nSodium 141 mmol/L")
    assert row.date_of_test=="2024-09-22" and row.date_type=="result"


def test_formfeed_ledger_boundary_resets_only_context_fresh_header_restarts():
    header="Measurement Test date Result Unit Interval\n"
    rows=parse(header+"Urea 2025-02-01 31 mg/dL 15-44\f"
               "Albumin 2025-02-02 4.2 g/dL 3-5\n"
               "Sodium 141 mmol/L\n"+header+"Urea 2025-02-03 33 mg/dL 15-44")
    assert [r.test_name for r in rows]==["Urea","Sodium","Urea"]
    assert [r.date_of_test for r in rows]==["2025-02-01",None,"2025-02-03"]


def test_formfeed_before_header_cannot_leak_later_date():
    row,=parse("Fictional cover\fTest Date: 2024-09-23\nSodium 141 mmol/L")
    assert row.date_of_test is None


@pytest.mark.parametrize("opener", ["Analyte:", "Analyte", "Analyte = Unknown", "Analyte | |", "| Analyte |", "Test", "Test:"])
def test_explicit_truncated_block_opener_cannot_leak_local_date(opener):
    row,=parse(opener+"\nTest Date: 2024-09-23\nSodium 141 mmol/L")
    assert row.test_name=="Sodium" and row.date_of_test is None


def test_test_only_notice_and_earlier_explicit_test_date_preserved():
    row,=parse("TEST ONLY fictional page\nTest Date: 2024-09-22\nAnalyte:\nTest Date: 2024-09-23\nSodium 141 mmol/L")
    assert row.date_of_test=="2024-09-22" and row.date_type=="test"
