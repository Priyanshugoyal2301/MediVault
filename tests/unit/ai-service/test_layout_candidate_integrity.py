"""Development-only fictional physical-row and dated-ledger regressions."""
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace

import pytest

from services.ai_service.parsers.report_parser import ReportParser


class FictionalText:
    def __init__(self, text):
        self.text = text
    def extract_text(self, *_):
        return self.text


def parse(text):
    return ReportParser(FictionalText(text)).parse(b"", "text/plain")


def test_novel_chemistry_rows_are_explicit_and_literal():
    rows = parse("Test date: 03/04/2025\n"
                 "Serum sodium 142 mmol/L 135-145\n"
                 "Uric acid: 5.1 mg/dL (3.0-6.8)\n"
                 "Alanine aminotransferase 21 U/L 1-40\n"
                 "Creatine kinase 74 U/L 25-120\n"
                 "Total bilirubin 0.7 mg/dL 0.2-1.3\n"
                 "BUN 18 mg/dL 7-25\nALT 20 U/L 1-40\nCK 80 U/L 20-120")
    assert [v.test_name for v in rows] == ["Sodium","Uric Acid","Alanine Aminotransferase","Creatine Kinase","Bilirubin Total"]
    assert [v.value_numeric for v in rows] == [Decimal(x) for x in ["142","5.1","21","74","0.7"]]
    assert [v.unit for v in rows] == ["mmol/L","mg/dL","U/L","U/L","mg/dL"]
    assert all(v.date_of_test == "2025-04-03" and v.source_row for v in rows)


def test_development_diagnostic_horizontal_columns_no_missing_value_invention():
    rows=parse("Mineral measurements\nMeasurement Result Unit Interval\n"
               "Chloride 103 mmol/L 97-108\nMagnesium 1.90 mg/dL 1.60-2.60\n"
               "Phosphate mg/dL 2.50-4.50\nEmpty result cells indicate no reported value.")
    assert [v.test_name for v in rows] == ["Chloride","Magnesium"]
    assert [v.value_numeric for v in rows] == [Decimal("103"),Decimal("1.90")]
    assert rows[0].reference_range_low == Decimal("97")
    assert rows[1].reference_range_high == Decimal("2.60")
    assert rows[0].date_of_test is None


def test_novel_iron_and_protein_aliases_do_not_overlap_or_invent_units():
    rows=parse("Serum iron 74 ug/dL (40-150)\n"
               "Transferrin saturation 31 % 15-45\n"
               "Transferrin 230 mg/dL 200-350\n"
               "Protein total 7.2 g/dL 6.0-8.1\n"
               "Albumin 3.8\nSaturation 99 % 15-45")
    assert [v.test_name for v in rows] == ["Iron","Transferrin Saturation","Transferrin","Total Protein","Albumin"]
    assert rows[-1].unit is None and rows[-1].value_numeric is None
    assert rows[-1].value_text == "3.8" and rows[-1].review_reason == "missing_unit"


def test_novel_dated_ledger_explicit_distinct_rows_and_unambiguous_dates():
    rows=parse("Archive date 2025-03-15\nMeasurement Test date Result Unit Interval\n"
               "Creatinine 2025-02-01 0.82 mg/dL 0.50-1.20\n\n"
               "Creatinine 2025-03-01 0.93 mg/dL 0.50-1.20\n"
               "Calcium 07/03/2025 9.4 mg/dL 8.0-10.0\n"
               "End of table\nSodium 142 mmol/L 135-145")
    assert [v.test_name for v in rows] == ["Creatinine","Creatinine","Calcium","Sodium"]
    assert [v.date_of_test for v in rows] == ["2025-02-01","2025-03-01","2025-03-07",None]
    assert [v.value_numeric for v in rows] == [Decimal("0.82"),Decimal("0.93"),Decimal("9.4"),Decimal("142")]
    assert [v.date_type for v in rows] == ["test","test","test",None]
    assert "2025-03-07" not in rows[2].source_row and "07/03/2025" in rows[2].source_row


def test_development_diagnostic_dated_ledger_not_archive_date():
    rows=parse("Archive extract: 2026-08-22\nMeasurement Test date Result Unit Interval\n"
               "Urea 2026-08-11 31 mg/dL 15-44\nUrea 2026-08-19 27 mg/dL 15-44\n"
               "Potassium 2026-08-11 4.20 mmol/L 3.50-5.00\n"
               "Potassium 2026-08-19 4.65 mmol/L 3.50-5.00\nArchive date is not a test date.")
    assert [v.date_of_test for v in rows] == ["2026-08-11","2026-08-19","2026-08-11","2026-08-19"]
    assert [v.value_numeric for v in rows] == [Decimal(x) for x in ("31","27","4.20","4.65")]


def test_pipe_header_single_delimiter_required_empty_cell_not_collapsed():
    rows=parse("| Analyte | Observation date | Value | Units | Reference range |\n"
               "| Potassium | 2025-07-01 | 4.4 | mmol/L | 3.0-5.0 |\n"
               "| Calcium | 2025-07-02 | | mg/dL | 8.0-10.0 |\n"
               "| Sodium | 2025-07-03 | 140 | | 130-150 |\n"
               "| Urea | 2025-07-04 | 28 | mg/dL | 15-40 |")
    assert [v.test_name for v in rows] == ["Potassium","Calcium","Sodium","Urea"]
    assert rows[-1].date_of_test == "2025-07-04"
    assert all(v.value_numeric is None and v.unit is None and v.date_of_test is None
               and v.review_reason == "ambiguous_or_empty_pipe_cells" for v in rows[1:3])


def test_partial_or_headerless_date_column_cannot_become_numeric_prefix():
    assert not parse("Urea 04/07/2025 31 mg/dL 15-40")
    assert not parse("Urea 2025-07-04 31 mg/dL 15-40")
    rows=parse("Measurement Test date Result Unit Interval\n"
               "Urea 2025-07-01 31\nmg/dL 15-40\n"
               "Albumin 2025-07-03 4.1 g/dL 3-5")
    assert not rows  # no cross-row reassembly or implied header restart


def test_bad_dated_numbers_dates_and_repeats_fail_closed():
    rows=parse("Measurement Test date Result Unit Interval\n"
               "Urea 2025-04-01 31 mg/dL 15-40\n"
               "Urea 2025-04-01 41 mg/dL 15-40\n"
               "Potassium 31/02/2025 4.1 mmol/L 3.0-5.0\n"
               "Alkaline phosphatase 2025-04-02 1,250 U/L 35-120\n"
               "Sodium 2025-04-02 140 mmol/L 150-130")
    assert [v.review_reason for v in rows] == [
        "conflicting_repeated_measurement","conflicting_repeated_measurement",
        "invalid_explicit_date","ambiguous_or_malformed_number","ambiguous_reference_range"]
    assert all(v.value_numeric is None for v in rows[:4])
    assert rows[2].date_of_test is None
    assert rows[3].value_text == "1,250"
    assert rows[-1].reference_range_low is rows[-1].reference_range_high is None


def test_transposed_vertical_and_narrative_layout_still_unsupported():
    assert not parse("Test Iron Ferritin\nReading 76 50\nUnit ug/dL ng/mL\nInterval 50-160 15-150")
    assert not parse("Albumin\nResult: 4.2\nUnit: g/dL\nInterval: 3-5")
    assert not parse("This paragraph mentions Magnesium 1.9 mg/dL")


def test_actual_parse_route_never_guesses_absent_unit(monkeypatch,tmp_path):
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
    normalizer_calls=[]
    def normalize_unit(name,unit):
        normalizer_calls.append((name,unit))
        return unit if unit else "INVENTED"
    parser=RegexDocumentParser(ocr=FictionalText("Albumin 3.8\nCreatinine 0.9 mg/dL (0.5-1.2)\nSodium 139 NA 135-145"))
    monkeypatch.setattr(route,"get_product_document_parser",lambda:parser)
    monkeypatch.setattr(route,"get_quality_checker",lambda:SimpleNamespace(check=lambda *_:SimpleNamespace(ok=True)))
    monkeypatch.setattr(route,"get_normalizer",lambda:SimpleNamespace(normalize_test_name=lambda n:n,normalize_unit=normalize_unit))
    app=FastAPI();app.include_router(route.router)
    app.dependency_overrides[route.get_settings]=lambda:SimpleNamespace(
        internal_service_key=key,storage_root=tmp_path,storage_backend="local",file_encryption_key=storage_key)
    req=dict(report_id="fictional-report",owner_id="fictional-owner",storage_path=str(stored),
             mime_type="image/png",expected_sha256=sha256(raw).hexdigest())
    with TestClient(app) as client:
        assert client.post("/parse",json=req).status_code==401
        response=client.post("/parse",json=req,headers={"X-Internal-Key":key})
        assert response.status_code==200
        rows=response.json()["values"]
        assert rows[0]["unit"] is rows[0]["value_numeric"] is None
        assert rows[0]["value_text"]=="3.8" and rows[0]["review_reason"]=="missing_unit"
        assert rows[1]["unit"]=="mg/dL" and rows[1]["value_numeric"]==0.9
        assert rows[2]["unit"] is rows[2]["value_numeric"] is None
        assert rows[2]["value_text"]=="139" and rows[2]["review_reason"]=="missing_unit"
    assert normalizer_calls==[("Creatinine","mg/dL")]


@pytest.mark.parametrize("line", [
    "| Sodium | | 139 | mmol/L | 135-145 |",
    "| Sodium | 139 | | 135-145 |",
    "| Sodium | 139 | mmol/L | 135-145 | EXTRA |",
    "| Sodium | 139 | mmol/L |",
    "Sodium || 139 | mmol/L | 135-145",
])
def test_ordinary_explicit_ambiguous_pipe_columns_remain_unresolved(line):
    row,=parse("Measurement Result Unit Interval\n"+line)
    assert row.test_name=="Sodium"
    assert row.value_numeric is row.value_text is row.unit is None
    assert row.reference_range_low is row.reference_range_high is None
    assert row.review_reason=="ambiguous_or_empty_pipe_cells"
    assert row.source_row==line


@pytest.mark.parametrize("placeholder", ["H","L","N","Normal","NA","N/A","unknown","nil","none","/","missing"])
def test_status_or_missing_token_not_an_observed_unit(placeholder):
    row,=parse(f"Albumin 4.2 {placeholder} 3-5")
    assert row.value_numeric is None and row.unit is None
    assert row.value_text=="4.2" and row.review_reason=="missing_unit"
    assert placeholder in row.source_row


def test_dated_placeholder_is_not_a_unit_but_explicit_date_remains():
    row,=parse("Measurement Test date Result Unit Interval\nSodium 2025-07-02 139 NA 135-145")
    assert row.value_numeric is None and row.unit is None
    assert row.value_text=="139" and row.review_reason=="missing_unit"
    assert row.date_of_test=="2025-07-02"


def test_valid_explicit_pipe_rows_still_extract_literal_values():
    row,=parse("Measurement Result Unit Interval\n| Sodium | 139 | mmol/L | 135-145 |")
    assert row.value_numeric==Decimal("139") and row.unit=="mmol/L"
    assert row.reference_range_low==Decimal("135")



def test_mixed_date_separators_are_not_an_explicit_valid_ledger_date():
    row,=parse("Measurement Test date Result Unit Interval\nUrea 03/04-2025 31 mg/dL 15-40")
    assert row.date_of_test is None and row.value_numeric is None
    assert row.review_reason=="invalid_explicit_date" and row.value_text=="31"
    assert "03/04-2025" in row.source_row


def test_slash_analyte_unit_token_preserved_when_complete():
    row,=parse("WBC 7100 /uL 4000-10000")
    assert row.value_numeric==Decimal("7100") and row.unit=="/uL"



def test_dated_missing_placeholder_unit_is_unresolved():
    row,=parse("Measurement Test date Result Unit Interval\nAlbumin 2025-07-02 4.2 missing 3-5")
    assert row.value_numeric is None and row.unit is None
    assert row.value_text=="4.2" and row.review_reason=="missing_unit"


@pytest.mark.parametrize(("line","expected"), [
    ("| Transferrin Saturation | | 31 | % | 15-50 |",["Transferrin Saturation"]),
    ("| Mean Corpuscular Haemoglobin Concentration | | 33 | g/dL | 30-35 |",["MCHC"]),
    ("| Creatinine Clearance | | 90 | mL/min | 70-110 |",[]),
    ("|| Creatinine | 1.1 | mg/dL | 0.5-1.2 |",[]),
])
def test_unresolved_pipe_row_requires_exact_complete_analyte_cell(line,expected):
    rows=parse("Measurement Result Unit Interval\n"+line)
    assert [v.test_name for v in rows]==expected
    assert all(v.value_numeric is None and v.review_reason=="ambiguous_or_empty_pipe_cells" for v in rows)
