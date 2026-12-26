"""
ai-service/parsers/report_parser.py

Orchestrates OCR → text → structured value extraction.
Returns a list of ParsedValue dicts that health-service stores in report_values.

Physical rows remain separate. Conflicting repeats are preserved as unresolved
raw candidates; no first-match substitution of a contradictory value.
"""

import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from packages.shared_utils import get_logger

from ..ocr.base import OcrBackend
from .dates import (
    DateCandidate,
    PRECEDENCE_RANKS,
    SemanticDateType,
    extract_dates,
    select_clinical_date,
    extract_line_observation_date,
)
from .patterns import ALL_PATTERNS

_DATE_LABEL = r"(?:sample collection date|specimen collection date|collection date|sample date|specimen date|sample collected on|specimen collected on|test date|date of test|tested(?: on)?|observation date|date of observation|report date|result date|analysis date)"
_HEADER_DATE = re.compile(r"^[ \t]*" + _DATE_LABEL + r"[ \t]*[:=]?[ \t]*(?:[0-9]{1,2}[/.-][0-9]{1,2}[/.-][0-9]{4}|[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}[ \t-]+[A-Za-z]{3,9}[ \t-]+[0-9]{4})[ \t]*$", re.IGNORECASE)


def _unambiguous_explicit_date(text: str) -> DateCandidate | None:
    """Select an explicit semantic date only if its highest-precedence tier agrees."""
    candidates = [c for c in extract_dates(text)
                  if c.date_type not in {SemanticDateType.ADMINISTRATIVE, SemanticDateType.UNLABELLED}]
    if not candidates:
        return None
    rank = min(PRECEDENCE_RANKS[c.date_type] for c in candidates)
    strongest = [c for c in candidates if PRECEDENCE_RANKS[c.date_type] == rank]
    if len({c.date_iso for c in strongest}) != 1:
        return None
    return select_clinical_date(strongest)

logger = get_logger(__name__)


@dataclass
class ParsedValue:
    test_name: str
    panel: str
    value_numeric: Decimal | None
    value_text: str | None
    unit: str | None
    reference_range_low: Decimal | None
    reference_range_high: Decimal | None
    reference_range_text: str | None
    date_of_test: str | None = None
    date_type: str | None = None
    date_confidence: float | None = None
    source_row: str | None = None
    review_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "test_name": self.test_name,
            "panel": self.panel,
            "value_numeric": self.value_numeric,
            "value_text": self.value_text,
            "unit": self.unit,
            "reference_range_low": self.reference_range_low,
            "reference_range_high": self.reference_range_high,
            "reference_range_text": self.reference_range_text,
            "date_of_test": self.date_of_test,
            "date_type": self.date_type,
            "date_confidence": self.date_confidence,
            "source_row": self.source_row,
            "review_reason": self.review_reason,
        }


NumberFormat = Literal["dot_only", "decimal_dot_grouped", "decimal_comma"]


def _to_decimal(raw: str | None, number_format: NumberFormat = "dot_only") -> Decimal | None:
    """Use an explicit source convention, never infer comma meaning from UI locale.

    Default accepts ordinary dot-decimal tokens only. A comma can represent
    decimal or grouping punctuation; without an established document convention
    retaining the original token is safer than inventing a numeric value.
    """
    if raw is None or len(raw) > 64:
        return None
    if number_format == "dot_only":
        valid = re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw)
        normalized = raw
    elif number_format == "decimal_dot_grouped":
        valid = re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", raw)
        normalized = raw.replace(",", "")
    elif number_format == "decimal_comma":
        valid = re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:\.[0-9]{3})+)(?:,[0-9]+)?", raw)
        normalized = raw.replace(".", "").replace(",", ".")
    else:
        raise ValueError("Unsupported source number convention")
    if not valid:
        return None
    try:
        return Decimal(normalized)
    except InvalidOperation:
        return None


class ReportParser:
    def __init__(self, ocr: OcrBackend, *, number_format: NumberFormat = "dot_only") -> None:
        self._ocr = ocr
        self._number_format = number_format
        self.last_document_date: DateCandidate | None = None

    def parse(self, file_bytes: bytes, mime_type: str) -> list[ParsedValue]:
        """
        Full pipeline: OCR → clean text → extract document date → extract values.
        Returns a (possibly empty) list of ParsedValue.
        """
        raw_text = self._ocr.extract_text(file_bytes, mime_type)
        cleaned = self._clean_text(raw_text)
        doc_date = self._document_header_date(cleaned)
        self.last_document_date = doc_date
        values = self._extract_values(cleaned, doc_date=doc_date)
        logger.info(
            "Parser extracted %d values from report",
            len(values),
        )
        return values

    def _clean_text(self, text: str) -> str:
        # Preserve physical rows across Windows/legacy OCR line endings.
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n")
        # Normalise whitespace runs and remove zero-width chars
        text = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", text)
        text = re.sub(r"[ \t]+", " ", text)
        return text

    @staticmethod
    def _document_header_date(text: str) -> DateCandidate | None:
        # Only explicitly labelled, stand-alone header lines may provide a
        # document date. Do not let another measurement's date leak into a
        # dateless observation. Stop at the first recognized measurement row.
        header = []
        for line in text.split("\n"):
            if any(pp.pattern.match(line) for pp in ALL_PATTERNS):
                break
            if _HEADER_DATE.fullmatch(line):
                header.append(line)
        return _unambiguous_explicit_date("\n".join(header)) if header else None

    def _extract_values(
        self, text: str, doc_date: DateCandidate | None = None
    ) -> list[ParsedValue]:
        if doc_date is None:
            doc_date = self._document_header_date(text)

        matches = sorted(
            ((match.start(), pp, match) for pp in ALL_PATTERNS for match in pp.pattern.finditer(text)),
            key=lambda item: item[0],
        )
        rows: list[tuple[ParsedValue, str]] = []
        for match_start, pp, match in matches:
            val_str, unit_str, ref_low_str, ref_high_str = match.groups()
            val_numeric = _to_decimal(val_str, self._number_format)
            low = _to_decimal(ref_low_str, self._number_format)
            high = _to_decimal(ref_high_str, self._number_format)

            # Partial/ambiguous/inverted bounds must not imply a normal result.
            if ref_low_str is not None and ref_high_str is not None:
                opening = text[match.end(2) if unit_str else match.end(1):match.start(3)].strip(" |\t")
                closing = text[match.end(4):match.end()].strip()
                balanced = (opening, closing) in {("", ""), ("(", ")"), ("[", "]")}
            else:
                balanced = False
            if not balanced or low is None or high is None or low > high:
                low = high = None
            ref_text = f"{ref_low_str}–{ref_high_str}" if ref_low_str and ref_high_str else None

            line_start = text.rfind("\n", 0, match_start) + 1
            line_end = text.find("\n", match.end())
            line_end = len(text) if line_end == -1 else line_end
            line_text = text[line_start:line_end]
            reason = None
            if val_numeric is None:
                reason = "ambiguous_or_malformed_number"
            # Only recognized trailing syntax is allowed after the parsed
            # fields. Scientific/scaled notation and grouped or malformed
            # numeric tails must not be interpreted as an ordinary prefix.
            tail = text[match.end():line_end].strip(" |\t")
            if unit_str and unit_str.lower() in {"test", "tested", "observation", "date", "collection"}:
                # A date-label word is not a laboratory unit.
                tail = (unit_str + " " + tail).strip()
                unit_str = None
            comparator = re.match(r"(?:\([<>]=?[ \t]*[0-9][0-9.,]*\)|[<>]=?[ \t]*[0-9][0-9.,]*)(?:[ \t]+|$)", tail)
            if comparator and ref_text is None:
                ref_text = comparator.group().strip()
                tail = tail[comparator.end():].strip(" |\t")
                if reason is None:
                    reason = "unsupported_reference_comparator"
            date_tail = re.fullmatch(
                _DATE_LABEL +
                r"[ \t]*[:=]?[ \t]*(?:[0-9]{1,2}[/.-][0-9]{1,2}[/.-][0-9]{4}|[0-9]{4}-[0-9]{2}-[0-9]{2})",
                tail, re.IGNORECASE,
            )
            if tail and not (date_tail and extract_line_observation_date(tail)):
                val_numeric = None
                reason = "unresolved_numeric_row_tail"
            if unit_str and len(unit_str) > 1 and unit_str[0].casefold() in {"e", "x", "/"} and unit_str[1].isnumeric():
                val_numeric = None
                reason = "unresolved_numeric_row_tail"
            if len(line_text) > 500:
                val_numeric = None
                reason = "source_row_too_long"
            if len(val_str) > 200:
                val_numeric = None
                reason = "numeric_token_too_long"
            if reason is None and ref_text is not None and (low is None or high is None):
                reason = "ambiguous_reference_range"
            if re.search(_DATE_LABEL, line_text, re.IGNORECASE):
                # Explicit but invalid row dates must remain unknown.
                chosen_date = _unambiguous_explicit_date(line_text)
            else:
                chosen_date = doc_date
            date_iso = chosen_date.date_iso if chosen_date else None
            date_type = (
                chosen_date.date_type.value
                if chosen_date and hasattr(chosen_date.date_type, "value")
                else str(chosen_date.date_type) if chosen_date else None
            )
            date_conf = chosen_date.confidence if chosen_date else None
            rows.append((ParsedValue(
                test_name=pp.test_name,
                panel=pp.panel,
                value_numeric=val_numeric,
                value_text=val_str if val_numeric is None and len(val_str) <= 200 else None,
                unit=unit_str,
                reference_range_low=low,
                reference_range_high=high,
                reference_range_text=ref_text,
                date_of_test=date_iso,
                date_type=date_type,
                date_confidence=date_conf,
                source_row=line_text if len(line_text) <= 500 else None,
                review_reason=reason,
            ), val_str))

        # Preserve all physical rows. Contradictions on the same or unknown
        # observation date cannot safely select a numeric value. Compare before
        # clearing any candidate, so every conflicting row is retained.
        by_test: dict[str, list[int]] = defaultdict(list)
        for i, (row, _) in enumerate(rows):
            by_test[row.test_name].append(i)

        def signature(row: ParsedValue) -> tuple[Any, ...]:
            return (row.value_numeric, row.value_text, row.unit, row.reference_range_text)

        conflicting: set[int] = set()
        for indexes in by_test.values():
            dated: dict[str | None, list[int]] = defaultdict(list)
            for i in indexes:
                dated[rows[i][0].date_of_test].append(i)
            # Same-date contradictions (including undocumented dates).
            for group in dated.values():
                if len({signature(rows[i][0]) for i in group}) > 1:
                    conflicting.update(group)
            # Unknown dates may coincide with any observed date. Do not
            # silently attach one value to a possibly contradictory date.
            unknown = dated.get(None, [])
            if unknown and len({signature(rows[i][0]) for i in indexes}) > 1:
                unknown_signatures = {signature(rows[i][0]) for i in unknown}
                conflicting.update(unknown)
                conflicting.update(i for i in indexes
                    if len(unknown_signatures) > 1 or signature(rows[i][0]) not in unknown_signatures)
        for i in conflicting:
            row, raw = rows[i]
            row.value_numeric = None
            row.value_text = raw if len(raw) <= 200 else None
            row.review_reason = "conflicting_repeated_measurement"
        results = [row for row, _ in rows]
        return results
