"""Explicit human confirmation of source-linked lab candidates, not clinical certification."""
import math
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
