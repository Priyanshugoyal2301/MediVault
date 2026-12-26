"""Explicit human confirmation of source-linked lab candidates, not clinical certification."""
from collections import Counter
import math
import re
import uuid
from datetime import date
from decimal import Decimal
from typing import Literal, Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_MAX_CANDIDATES = 250
FIELDS = {
    'test_name': 200, 'panel': 100, 'value_text': 200, 'unit': 100,
    'reference_range_text': 200, 'date_of_test': 10, 'date_type': 50,
    'date_confidence': 20, 'source_provenance': 200, 'source_row': 500, 'review_reason': 200,
}
NUMBERS = ('value_numeric', 'reference_range_low', 'reference_range_high')


def candidate(row, *, identity=None):
    """Retain the bounded proposed tuple; the original document remains authority."""
    def read(key):
        return row.get(key) if isinstance(row, dict) else getattr(row, key, None)
    out = {'id': str(identity or uuid.uuid4())}
    for key, limit in FIELDS.items():
        value = read(key)
        if isinstance(value, date):
            value = value.isoformat()
        out[key] = str(value)[:limit] if value is not None else None
    out['test_name'] = out['test_name'] or '(Unrecognized measurement)'
    for key in NUMBERS:
        value = read(key)
        try:
            numeric = float(value) if value is not None else None
        except (ValueError, TypeError, OverflowError):
            numeric = None
        out[key] = numeric if numeric is not None and math.isfinite(numeric) else None
    return out


def drafts(rows):
    if not isinstance(rows, list) or len(rows) > _MAX_CANDIDATES:
        raise ValueError('Extraction candidate count is invalid')
    if any(not isinstance(row, dict) for row in rows):
        raise ValueError('Invalid extraction candidate')
    return [candidate(row) for row in rows]


def valid_candidate_set(rows):
    """Fail closed on damaged/oversized persisted drafts; do not repair in place."""
    if not isinstance(rows, list) or not 1 <= len(rows) <= _MAX_CANDIDATES:
        return False
    ids = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", *FIELDS, *NUMBERS}:
            return False
        try:
            identity = row["id"]
            if not isinstance(identity, str) or str(uuid.UUID(identity)) != identity or identity in ids:
                return False
            ids.add(identity)
        except (ValueError, TypeError, AttributeError):
            return False
        if not isinstance(row["test_name"], str) or not row["test_name"].strip():
            return False
        for key, limit in FIELDS.items():
            value = row[key]
            if value is not None and (not isinstance(value, str) or len(value) > limit):
                return False
        for key in NUMBERS:
            value = row[key]
            if value is not None:
                try:
                    if type(value) not in (int, float) or not math.isfinite(value):
                        return False
                except OverflowError:
                    return False
    return True


def valid_source_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def canonical_uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


Text200 = Annotated[str, Field(min_length=1, max_length=200)]
Text100 = Annotated[str, Field(min_length=1, max_length=100)]
Number = Annotated[Decimal, Field(max_digits=10, decimal_places=4, allow_inf_nan=False)]


class ReviewedTuple(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    test_name: Text200
    panel: Text100 | None = None
    value_numeric: Number | None = None
    value_text: Text200 | None = None
    unit: Text100 | None = None
    reference_range_low: Number | None = None
    reference_range_high: Number | None = None
    reference_range_text: Text200 | None = None
    date_of_test: date | None = None

    @field_validator("date_of_test", mode="before")
    @classmethod
    def exact_printed_date(cls, value):
        if value is None or type(value) is date:
            return value
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError("Measurement date must be YYYY-MM-DD or null")
        return value

    @model_validator(mode='after')
    def valid_tuple(self):
        if (self.value_numeric is None) == (self.value_text is None):
            raise ValueError('Provide exactly one numeric or text measurement')
        if self.value_numeric is not None and self.unit is None:
            raise ValueError('Confirm the measurement unit as printed')
        if self.reference_range_low is not None and self.reference_range_high is not None and self.reference_range_low > self.reference_range_high:
            raise ValueError('Reference range is reversed')
        if self.date_of_test is not None and self.date_of_test > date.today():
            raise ValueError('Measurement date cannot be in the future')
        return self


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    candidate_id: uuid.UUID
    action: Literal['approve', 'reject']
    corrected: ReviewedTuple | None = None

    @model_validator(mode='after')
    def match_action(self):
        if (self.action == 'approve') != (self.corrected is not None):
            raise ValueError('Only approvals include a reviewed tuple')
        return self


class LabReviewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    original_compared: Literal[True]
    source_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    decisions: list[ReviewDecision] = Field(min_length=1, max_length=_MAX_CANDIDATES)

    @field_validator("original_compared", mode="before")
    @classmethod
    def strictly_true(cls, value):
        if value is not True:
            raise ValueError("Original comparison must be explicitly confirmed")
        return value


def reviewed_values(body, candidates):
    if not valid_candidate_set(candidates):
        raise ValueError("Invalid review candidates")
    expected = {row['id'] for row in candidates}
    actual = [str(d.candidate_id) for d in body.decisions]
    if len(actual) != len(set(actual)) or len(expected) != len(candidates) or set(actual) != expected:
        raise ValueError('Review all current candidates exactly once')
    result = []
    for decision in body.decisions:
        if decision.action == 'approve':
            value = decision.corrected.model_dump()
            value['source_provenance'] = 'Human compared selected measurement with original document'
            result.append(value)
    return result


def receipt_approved_values(report):
    """Return exact validated approved tuples, or None for an unavailable receipt."""
    if (report.document_kind != "report" or report.storage_path.startswith("demo://")
            or report.parsed_status != "complete" or report.lab_reviewed_at is None
            or not valid_source_sha(report.content_sha256)):
        return None
    receipt = report.lab_review
    if (not isinstance(receipt, dict) or receipt.get("source_sha256") != report.content_sha256
            or not canonical_uuid(receipt.get("reviewer_id")) or not canonical_uuid(receipt.get("patient_id"))
            or (report.patient_id is not None and receipt["patient_id"] != str(report.patient_id))
            or not valid_candidate_set(report.lab_drafts)):
        return None
    try:
        original_decision = LabReviewRequest.model_validate(receipt.get("decisions"))
        if original_decision.source_sha256 != report.content_sha256:
            return None
        return reviewed_values(original_decision, report.lab_drafts)
    except ValueError:
        return None


def reviewed_receipt_valid(report):
    """One complete semantic receipt gate for document, history and QA readers."""
    return receipt_approved_values(report) is not None


_COMMON_PROJECTED = (
    "test_name", "value_numeric", "value_text", "unit", "date_of_test",
    "reference_range_low", "reference_range_high", "source_provenance",
    "analyte_canonical", "concept_id", "loinc_code", "date_type", "date_confidence",
)


def _projection_signature(value, source_id_field):
    """Compare only the actual projected columns; no approximate numeric match."""
    if source_id_field == "source_report_id":
        fields = (*_COMMON_PROJECTED, "flag")
    elif source_id_field == "report_id":
        fields = (*_COMMON_PROJECTED, "panel", "reference_range_text",
                  "explanation_en", "explanation_hi")
    else:
        return None
    parts = []
    for field in fields:
        item = value.get(field) if isinstance(value, dict) else getattr(value, field, None)
        if item is not None:
            if field in NUMBERS:
                if type(item) not in (Decimal, int, float):
                    return None
                item = Decimal(str(item))
                if not item.is_finite():
                    return None
            elif field == "date_of_test":
                if type(item) is not date:
                    return None
            elif not isinstance(item, str):
                return None
        parts.append(item)
    return tuple(parts)


def validated_clinical_rows(joined, source_id_field):
    """Bound each report to its exact approved tuple multiset; no extra stale rows."""
    allowed = {}
    emitted_ids = set()
    for row, report in joined:
        if report is None or getattr(row, source_id_field) != report.id or row.owner_id != report.owner_id:
            continue
        if report.id not in allowed:
            accepted = receipt_approved_values(report) or []
            allowed[report.id] = Counter(
                _projection_signature(value, source_id_field) for value in accepted
                if source_id_field != "source_report_id" or value["date_of_test"] is not None
            )
        signature = _projection_signature(row, source_id_field)
        row_id = getattr(row, "id", None)
        if (signature is not None and isinstance(row_id, uuid.UUID)
                and row_id not in emitted_ids and allowed[report.id][signature] > 0):
            allowed[report.id][signature] -= 1
            emitted_ids.add(row_id)
            yield row
