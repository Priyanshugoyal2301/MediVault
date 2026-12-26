"""Fictional development regressions, not the frozen OCR corpus or clinical truth."""
from decimal import Decimal

import pytest

from services.ai_service.parsers.report_parser import ReportParser


class TextOnly:
    def __init__(self, text):
        self.text = text

    def extract_text(self, *_):
        return self.text


def parse(text, **kwargs):
    return ReportParser(TextOnly(text), **kwargs).parse(b"", "text/plain")


def test_analyte_aliases_only_at_row_start():
    out = parse("  | Free T3 : 2.3 pg/mL (2.0-4.0)\n"
                "  VLDL Cholesterol : 21 mg/dL (0-40)\n"
                "Unknown-Hb : 12.0 g/dL\n"
                "Narrative mentions TSH 9.4")
    assert [x.test_name for x in out] == ["Free T3", "VLDL Cholesterol"]
    assert out[0].source_row == " | Free T3 : 2.3 pg/mL (2.0-4.0)"
    assert out[0].reference_range_low == Decimal("2.0")


def test_no_cross_line_values_units_or_reference_ranges():
    out = parse("WBC\n9010 /uL\nHaemoglobin : 14.1\n"
                "g/dL (10-17)\nRBC : 4.5 mill/cumm\n(4.0-5.5)")
    assert [x.test_name for x in out] == ["Haemoglobin", "RBC"]
    assert out[0].unit is None and out[0].reference_range_low is None
    assert out[1].reference_range_low is None


@pytest.mark.parametrize("raw", ["9,100", "9,10", "1,2,3", "3..5", "3.", "1,234.5", "12,"])
def test_unknown_source_convention_never_invents_number(raw):
    row, = parse(f"WBC : {raw} /uL (4000-11000)")
    assert row.value_numeric is None
    assert row.value_text == raw
    assert row.review_reason == "ambiguous_or_malformed_number"


@pytest.mark.parametrize(("fmt","raw","expected"), [
    ("decimal_dot_grouped", "9,100.5", Decimal("9100.5")),
    ("decimal_comma", "9.100,5", Decimal("9100.5")),
    ("decimal_comma", "1,5", Decimal("1.5")),
    ("dot_only", "12.8", Decimal("12.8")),
])
def test_explicit_source_conventions(fmt,raw,expected):
    row, = parse(f"Haemoglobin : {raw} g/dL",number_format=fmt)
    assert row.value_numeric == expected
    assert row.source_row and raw in row.source_row


def test_incomplete_or_attached_numbers_do_not_make_numeric_candidate():
    assert parse("RBC : 4.5x9 mill/cumm") == []
    row, = parse("WBC : 9 100 /uL")
    assert row.value_numeric is None
    assert row.review_reason == "unresolved_numeric_row_tail"


def test_conflicting_same_date_rows_retained_in_source_order_but_unresolved():
    out = parse("Test Date: 10/02/2024\nTSH : 2.1 uIU/mL (0.4-4.0)\n"
                "Haemoglobin : 13.4 g/dL (12.0-17.0)\n"
                "TSH : 4.8 uIU/mL (0.4-4.0)")
    assert [v.test_name for v in out] == ["TSH", "Haemoglobin", "TSH"]
    assert [out[0].value_text,out[2].value_text] == ["2.1","4.8"]
    assert out[0].value_numeric is None and out[2].value_numeric is None
    assert out[0].review_reason == out[2].review_reason == "conflicting_repeated_measurement"
    assert out[1].value_numeric == Decimal("13.4")


def test_identical_and_explicitly_different_date_rows_remain_separate():
    out = parse("WBC : 9000 /uL Test Date: 02/03/2024\n"
                "WBC : 9000 /uL Test Date: 02/03/2024\n"
                "WBC : 9500 /uL Test Date: 06/03/2024")
    assert len(out) == 3
    assert [x.value_numeric for x in out] == [Decimal("9000"),Decimal("9000"),Decimal("9500")]
    assert [x.date_of_test for x in out] == ["2024-03-02","2024-03-02","2024-03-06"]


def test_ambiguous_or_inverted_reference_range_never_normalizes():
    out = parse("WBC : 9300 /uL (4,000-11,000)\nTSH : 1.8 uIU/mL (4.0-0.4)")
    assert all(x.reference_range_low is None and x.reference_range_high is None for x in out)
    assert all(x.review_reason == "ambiguous_reference_range" for x in out)
    assert out[0].reference_range_text == "4,000–11,000"


def test_authenticated_parse_route_preserves_unresolved_draft_metadata(monkeypatch, tmp_path):
    """Actual FastAPI route, internal auth and encrypted input; OCR text fixture."""
    from hashlib import sha256
    from types import SimpleNamespace

    from cryptography.fernet import Fernet
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from packages.shared_utils.vault_crypto import encrypt_document
    from services.ai_service.adapters.document_parser import RegexDocumentParser
    from services.ai_service.routers import parse as route

    key = "test-only-internal-secret-at-least-thirty-two-characters"
    storage_key = Fernet.generate_key().decode()
    raw = b"Fictional document bytes, OCR supplied by TextOnly"
    stored = tmp_path / "fixture.bin"
    stored.write_bytes(encrypt_document(raw, storage_key))
    row_text = "WBC : 9,100 /uL (4000-11000)"
    parser = RegexDocumentParser(ocr=TextOnly(row_text))
    monkeypatch.setattr(route, "get_product_document_parser", lambda: parser)
    monkeypatch.setattr(route, "get_quality_checker", lambda: SimpleNamespace(check=lambda *_: SimpleNamespace(ok=True)))
    monkeypatch.setattr(route, "get_normalizer", lambda: SimpleNamespace(
        normalize_test_name=lambda name: name, normalize_unit=lambda _name, value: value
    ))
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[route.get_settings] = lambda: SimpleNamespace(
        internal_service_key=key, storage_root=tmp_path,
        storage_backend="local", file_encryption_key=storage_key,
    )
    request = dict(report_id="synthetic-report", owner_id="synthetic-owner",
        storage_path=str(stored),mime_type="image/png",expected_sha256=sha256(raw).hexdigest())
    with TestClient(app) as client:
        assert client.post("/parse",json=request).status_code == 401
        response = client.post("/parse",json=request,headers={"X-Internal-Key":key})
        assert response.status_code == 200
        row, = response.json()["values"]
        assert row["value_numeric"] is None
        assert row["value_text"] == "9,100"
        assert row["source_row"] == row_text
        assert row["review_reason"] == "ambiguous_or_malformed_number"
        # The result carries no assertion of a verified timeline or diagnosis.
        assert row["status"] == "unknown"
        assert row["source_provenance"].endswith("requires review")
        assert response.json()["report_date"] is None
        assert response.json()["date_of_test"] is None
        dated_parser = RegexDocumentParser(ocr=TextOnly(
            "WBC: 7100 /uL Test Date: 15/03/2024\nTSH: 2.4 uIU/mL"))
        monkeypatch.setattr(route, "get_product_document_parser", lambda: dated_parser)
        dated = client.post("/parse",json=request,headers={"X-Internal-Key":key}).json()
        assert dated["report_date"] is None and dated["date_of_test"] is None
        assert [value["date_of_test"] for value in dated["values"]] == ["2024-03-15",None]
        from services.ai_service.parsers.report_parser import ParsedValue
        for field, malformed in [("source_row","F"*501), ("source_row",17), ("review_reason","R"*201), ("review_reason",17)]:
            bad = ParsedValue("WBC", "CBC", None, "9,100", None, None, None, None)
            setattr(bad, field, malformed)
            monkeypatch.setattr(route,"get_product_document_parser",lambda:SimpleNamespace(parse_as_legacy=lambda *_:[bad]))
            rejected=client.post("/parse",json=request,headers={"X-Internal-Key":key})
            assert rejected.status_code == 422
            assert rejected.json() == {"detail":{"code":"invalid_candidate_metadata"}}


@pytest.mark.parametrize("raw", ["8×10^3/uL", "8 *10^3/uL", "8/900 /uL",
                                "8·900 /uL", "8 e3 /uL", "8 e3", "8 /900",
                                "8 x10", "8 900 invalid", "8;900"])
def test_unsupported_scaled_or_grouped_token_never_yields_prefix(raw):
    row, = parse(f"WBC : {raw}")
    assert row.value_numeric is None
    assert row.review_reason == "unresolved_numeric_row_tail"
    assert raw in row.source_row


@pytest.mark.parametrize("sep", ["\r","\r\n","\n","\f"])
def test_physical_row_breaks_preserve_conflicts(sep):
    out = parse(sep.join(["Hb : 13.3 g/dL (12-18)","Hb : 14.7 g/dL (12-18)"]))
    assert len(out) == 2
    assert [x.value_text for x in out] == ["13.3","14.7"]
    assert all(x.value_numeric is None and x.review_reason == "conflicting_repeated_measurement" for x in out)


@pytest.mark.parametrize("bounds", ["(0.4-4.0","(0.4-4.0]","[0.4-4.0)","0.4-4.0)"])
def test_unbalanced_reference_delimiters_never_supply_bounds(bounds):
    row, = parse(f"TSH : 2.1 uIU/mL {bounds}")
    assert row.reference_range_low is row.reference_range_high is None
    assert row.review_reason == "ambiguous_reference_range"


def test_overlong_raw_token_preserves_unresolved_state_without_unbounded_text():
    row, = parse(f"WBC : {'1'*600} /uL")
    assert row.value_numeric is None and row.value_text is None
    assert row.source_row is None and row.review_reason == "numeric_token_too_long"


def test_comparator_and_date_tail_remain_review_only():
    row, = parse("Total Cholesterol : 185 mg/dL (< 200) Tested: 12/01/2024")
    assert row.value_numeric == Decimal("185")
    assert row.reference_range_text == "(< 200)"
    assert row.reference_range_low is row.reference_range_high is None
    assert row.review_reason == "unsupported_reference_comparator"
    assert row.date_of_test == "2024-01-12"


def test_dateless_repeat_not_inferred_from_other_observation_rows():
    out = parse("WBC: 7100 /uL Test Date: 15/03/2024\n"
                "WBC: 8300 /uL Test Date: 16/03/2024\n"
                "WBC: 9700 /uL")
    assert [v.date_of_test for v in out] == ["2024-03-15","2024-03-16",None]
    assert all(v.value_numeric is None and v.review_reason == "conflicting_repeated_measurement" for v in out)


def test_header_fallback_only_and_invalid_explicit_row_date_never_inherits():
    out = parse("Collection Date: 10/02/2024\n"
                "WBC: 7300 /uL\n"
                "TSH: 2.2 uIU/mL Test Date: 31/02/2024\n"
                "Hb: 13.4 g/dL Test Date: 11/02/2024")
    assert [v.date_of_test for v in out] == ["2024-02-10",None,"2024-02-11"]
    assert out[1].value_numeric is None


@pytest.mark.parametrize("raw", ["8 E³","8 x₃","8 /³"])
def test_unicode_exponent_marker_never_yields_prefix(raw):
    row, = parse(f"WBC: {raw}")
    assert row.value_numeric is None and row.review_reason == "unresolved_numeric_row_tail"


def test_equal_precedence_conflicting_header_dates_are_unknown():
    row, = parse("Test Date: 01/02/2024\nTest Date: 03/02/2024\nWBC: 8000 /uL")
    assert row.date_of_test is None


def test_consistent_same_tier_and_distinct_precedence_headers():
    row, = parse("Specimen Date: 09/05/2023\nSample Date: 09/05/2023\nTest Date: 10/05/2023\nWBC: 8100 /uL")
    assert row.date_of_test == "2023-05-09" and row.date_type == "collection"


@pytest.mark.parametrize("header", [
    "Sample Coll Date: 14/01/2024 08:30 AM    Report Dt : 15/01/2024",
    "Report Dt: 15/01/2024 | Sample Coll Date: 14/01/2024 08:30 AM",
    "Sample Coll Date=14/01/2024 23:59; Report Dt=15/01/2024",
    "Sample Coll Date: 14/01/2024; Sample Date: 14/01/2024; Report Dt: 15/01/2024",
])
def test_explicit_colocated_header_dates_use_collection_precedence(header):
    out = parse(header+"\nWBC: 7500 /uL\nTSH: 2.5 uIU/mL Test Date: 16/01/2024")
    assert [v.date_of_test for v in out] == ["2024-01-14","2024-01-16"]
    assert [v.date_type for v in out] == ["collection","test"]


@pytest.mark.parametrize("bad_header", [
    "Sample Coll Date: 14/01/2024 08:30 AM Report Dt: 32/01/2024",
    "Sample Coll Date: 14/01/2024 25:99 AM Report Dt: 15/01/2024",
    "Sample Coll Date: 14/01/2024 13:30 AM Report Dt: 15/01/2024",
    "Sample Coll Date: 14/01/2024 Report Dt: 15/01/2024 WBC 7200",
    "Sample Coll Date: 14/01/2024 Report Dt: 15/01/2024.2",
    "Sample Coll Date: 14/01/2024Report Dt: 15/01/2024",
    "Sample Coll Date: 14/01/2024 Report Dt 15/01/2024",
    "Sample Coll Date 14/01/2024 Report Dt: 15/01/2024",
    "Sample Coll Date: 14/01/2024 Sample Date: 15/01/2024 Report Dt: 16/01/2024",
    "Sample Coll Date: 14/01/2024 and Report Dt: 15/01/2024",
    "Sample Coll Date: 14/01/2024 Report Dt: 15/01/2024;",
])
def test_malformed_or_same_tier_conflicting_header_blocks_fallback(bad_header):
    row, = parse(bad_header+"\nWBC: 7500 /uL")
    assert row.date_of_test is None and row.date_type is None


def test_mixed_header_after_measurement_cannot_supply_document_date():
    out=parse("WBC: 7500 /uL\nSample Coll Date: 14/01/2024 Report Dt: 15/01/2024\nTSH: 2.5 uIU/mL")
    assert all(v.date_of_test is None for v in out)


def test_prefix_prose_or_row_cannot_spoof_header():
    out=parse("Note mentions Sample Coll Date: 14/01/2024 Report Dt: 15/01/2024\n"
              "WBC: 7500 /uL Test Date: 16/01/2024\nTSH: 2.5 uIU/mL")
    assert [v.date_of_test for v in out] == ["2024-01-16",None]


def test_malformed_header_line_invalidates_other_valid_header():
    row,=parse("Collection Date: 14/01/2024\nReport Dt: 31/02/2024\nWBC: 7500 /uL")
    assert row.date_of_test is None
