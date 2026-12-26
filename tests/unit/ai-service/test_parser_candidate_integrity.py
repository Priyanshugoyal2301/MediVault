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
