"""
ai-service/parsers/report_parser.py

Orchestrates OCR → text → structured value extraction.
Returns a list of ParsedValue dicts that health-service stores in report_values.

Physical rows remain separate. Conflicting repeats are preserved as unresolved
raw candidates; no first-match substitution of a contradictory value.
"""

import inspect
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from packages.shared_utils import get_logger

from ..ocr.base import DocumentText, OcrBackend, PageText
from .dates import (
    DateCandidate,
    PRECEDENCE_RANKS,
    CONFIDENCE_BY_TYPE,
    SemanticDateType,
    extract_dates,
    parse_date_string,
    select_clinical_date,
    extract_line_observation_date,
)
from .patterns import ALL_PATTERNS, LEDGER_HEADER, LEDGER_LIKE
from .page_blocks import ExplicitBlock, possible_block_start, scan_page_blocks

_DATE_LABEL = r"(?:sample collection date|specimen collection date|collection date|sample date|specimen date|sample collected on|specimen collected on|test date|date of test|tested(?: on)?|observation date|date of observation|report date|result date|analysis date)"
# Header-only label vocabulary. Observation-row date parsing remains separate.
_HEADER_LABELS = {
    SemanticDateType.COLLECTION: (
        "sample collection date", "specimen collection date",
        "sample coll date", "specimen coll date", "collection date", "coll date",
        "sample date", "specimen date", "sample collected on", "specimen collected on",
    ),
    SemanticDateType.TEST: (
        "test date", "date of test", "tested on", "tested",
        "observation date", "date of observation", "analysis date",
    ),
    SemanticDateType.RESULT: ("result date",),
    SemanticDateType.REPORT: ("report date", "report dt"),
}
_HEADER_TYPES = {label: kind for kind, labels in _HEADER_LABELS.items() for label in labels}
_HEADER_LABEL = "(?:" + "|".join(re.escape(label) for label in sorted(_HEADER_TYPES, key=len, reverse=True)) + ")"
_HEADER_PREFIX = re.compile(_HEADER_LABEL + r"(?=[ \t:=]|$)", re.IGNORECASE)
_HEADER_VALUE = r"(?:[0-9]{1,2}[/.-][0-9]{1,2}[/.-][0-9]{4}|[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}[ \t-]+[A-Za-z]{3,9}[ \t-]+[0-9]{4})"
_HEADER_TIME = r"(?:[ \t]+(?:(?:0?[1-9]|1[0-2]):[0-5][0-9][ \t]*(?:AM|PM)|(?:[01]?[0-9]|2[0-3]):[0-5][0-9]))?"
_HEADER_SEGMENT = re.compile(
    r"(?P<label>" + _HEADER_LABEL + r")(?=[ \t:=]|$)[ \t]*(?P<delimiter>[:=])?[ \t]*"
    r"(?P<date>" + _HEADER_VALUE + r")" + _HEADER_TIME,
    re.IGNORECASE,
)
_HEADER_SEPARATOR = re.compile(r"(?:[ \t]*[|;][ \t]*|[ \t]+)")


def _header_line_candidates(line: str) -> list[DateCandidate] | None:
    """Accept only a complete line of explicitly labelled date segments.

    None denotes a malformed or mixed-content header, not a usable prefix.
    Multiple segments require a delimiter on each label, to avoid treating
    prose or an observation row as a document-global date.
    """
    text = line.strip()
    pos = 0
    candidates = []
    delimiters = []
    while pos < len(text):
        match = _HEADER_SEGMENT.match(text, pos)
        if match is None:
            return None
        value = parse_date_string(match["date"])
        if value is None:
            return None
        kind = _HEADER_TYPES[match["label"].lower()]
        candidates.append(DateCandidate(
            date_value=value, date_iso=value.isoformat(), date_type=kind,
            confidence=CONFIDENCE_BY_TYPE[kind], raw_match=match["date"],
            label_text=match["label"],
        ))
        delimiters.append(match["delimiter"])
        pos = match.end()
        if pos == len(text):
            break
        separator = _HEADER_SEPARATOR.match(text, pos)
        if separator is None or separator.end() == len(text):
            return None
        pos = separator.end()
    if len(candidates) > 1 and not all(delimiters):
        return None
    return candidates


# Only finite, literal panel metadata and explicit visit-token syntax.
_PANEL_NAMES = (
    "serum electrolytes", "serum chemistry", "electrolyte panel", "electrolytes",
    "complete blood count", "cbc", "renal function", "renal", "liver chemistry",
    "liver function", "lipid profile", "thyroid profile", "thyroid", "hba1c",
    "iron studies", "muscle chemistry", "chemistry",
)
_PANEL_META = re.compile(
    r"^[ \t]*Panel[ \t]*:[ \t]*(?:"+"|".join(re.escape(x) for x in _PANEL_NAMES)+
    r")(?:[ \t]*[|;][ \t]*|[ \t]+)(?P<dates>.+)$",re.IGNORECASE,
)
_VISIT_META = re.compile(
    r"^[ \t]*Visit(?:[ \t]+|[ \t]*:[ \t]*)[A-Za-z0-9][A-Za-z0-9_-]{0,31}"
    r"[ \t]*\|[ \t]*(?P<dates>.+)$",re.IGNORECASE,
)
_OBSERVATION_HEADER_TYPES = frozenset({SemanticDateType.COLLECTION,SemanticDateType.TEST})


# Detection-only vocabulary. The normalized surface must never provide
# positive date parsing or convert malformed section names to valid dates.
_NEGATIVE_OBSERVATION_HEADER = re.compile(
    r"^(?:date of collection|collected date|collected on|collected at|"
    r"date of examination|examination date|examined on|testing date|"
    r"testing|performed on|date of analysis|test dt|coll dt|"
    r"sample coll|specimen coll)(?=[ :|=]|$)",re.IGNORECASE,
)
_NEGATIVE_META_OPENER = re.compile(
    r"^(?:Panel|Visit)(?=[ :|=]|$|[A-Za-z0-9_-]+(?:[ :|=]|$))",
    re.IGNORECASE,
)

def _negative_header_surface(line: str) -> str:
    line=re.sub(r"[\u200b\u200c\u200d\ufeff\u2060]", "", line)
    return " ".join(line.split()).lstrip(" |")

def _suspicious_meta(line: str) -> bool:
    return bool(_NEGATIVE_META_OPENER.match(_negative_header_surface(line)))

def _suspicious_observation_header(line: str) -> bool:
    normalized=_negative_header_surface(line)
    match=_HEADER_PREFIX.match(normalized)
    return bool((match and _HEADER_TYPES[match.group().lower()] in _OBSERVATION_HEADER_TYPES)
                or _NEGATIVE_OBSERVATION_HEADER.match(normalized))


def _page_date_candidates(text: str, *, mixed: bool=False) -> list[DateCandidate] | None:
    if len(text)>200:
        return None
    if mixed:
        first=_HEADER_SEGMENT.match(text.strip())
        if first is None or first["delimiter"]!=":":
            return None
    candidates=_header_line_candidates(text)
    if not candidates:
        return None
    # The shared legacy date parser accepts mixed numeric separators; do
    # not silently interpret that malformed syntax in new page contexts.
    for c in candidates:
        raw=c.raw_match
        if re.fullmatch(r"[0-9]{1,2}[/.-][0-9]{1,2}[/.-][0-9]{4}",raw) and not re.fullmatch(r"[0-9]{1,2}([/.-])[0-9]{1,2}\1[0-9]{4}",raw):
            return None
    return candidates


def _page_header_context(page: PageText, blocks: tuple[ExplicitBlock,...]) -> DateCandidate | None:
    """One explicit collection/test header on this physical page only."""
    raw=page.text.replace("\r\n","\n").replace("\r","\n")
    all_lines=re.split(r"[\n\f]",raw)
    meta_lines=[line for line in all_lines if _suspicious_meta(line)]
    if len(meta_lines)>1:
        return None
    # A form-feed is a hard context boundary, not an invented physical page.
    prefix_lines=raw.split("\f",1)[0].split("\n")
    candidates=[]
    seen_meta=False
    prefix_end=len(prefix_lines)
    for i,line in enumerate(prefix_lines):
        if possible_block_start(line) or LEDGER_HEADER.fullmatch(line) or any(pp.pattern.match(line) for pp in ALL_PATTERNS):
            prefix_end=i
            break
        if _suspicious_meta(line):
            match=_PANEL_META.fullmatch(line) or _VISIT_META.fullmatch(line)
            selected=_page_date_candidates(match["dates"],mixed=True) if match and len(line)<=200 else None
            if not selected or not any(c.date_type in _OBSERVATION_HEADER_TYPES for c in selected):
                return None
            candidates.extend(selected)
            seen_meta=True
        elif _HEADER_PREFIX.match(line.lstrip()):
            selected=_page_date_candidates(line)
            if not selected:
                return None
            candidates.extend(selected)
        elif _suspicious_observation_header(line):
            return None
    # A section opener later in the page, even malformed, prevents assigning
    # a single context to earlier/later observations.
    if meta_lines and not seen_meta:
        return None
    # A later explicit observation-date header not owned by a validated
    # block may start an unlabeled section. Do not transfer either date.
    own_date_lines={block.end_line-1 for block in blocks if block.date_text is not None}
    for i in range(prefix_end,len(prefix_lines)):
        line=prefix_lines[i]
        if _suspicious_observation_header(line) and i not in own_date_lines:
            return None
    return _unambiguous_ranked_date([c for c in candidates if c.date_type in _OBSERVATION_HEADER_TYPES])


def _page_date_provenance(candidate: DateCandidate) -> str:
    # Only finite semantic label and literal date; never section identifier,
    # subject identity, guessed location or authenticated provenance.
    return ("Uploaded document; automated extraction requires review; "
            f"draft date from explicit same-page {candidate.label_text}: {candidate.raw_match}")


def _unambiguous_ranked_date(candidates: list[DateCandidate]) -> DateCandidate | None:
    if not candidates:
        return None
    rank = min(PRECEDENCE_RANKS[c.date_type] for c in candidates)
    strongest = [c for c in candidates if PRECEDENCE_RANKS[c.date_type] == rank]
    if len({c.date_iso for c in strongest}) != 1:
        return None
    return select_clinical_date(strongest)


def _unambiguous_explicit_date(text: str) -> DateCandidate | None:
    """Select an explicit semantic date only if its highest-precedence tier agrees."""
    candidates = [c for c in extract_dates(text)
                  if c.date_type not in {SemanticDateType.ADMINISTRATIVE, SemanticDateType.UNLABELLED}]
    return _unambiguous_ranked_date(candidates)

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
    source_provenance: str | None = None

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
            "source_provenance": self.source_provenance,
        }


# Report status/missing markers are not observed laboratory units.
_UNIT_PLACEHOLDERS = frozenset({
    "h", "l", "n", "high", "low", "normal", "abnormal",
    "na", "n/a", "n.a.", "unknown", "none", "nil", "null", "not", "missing",
    "-", "--", "–", "—", "/",
})


def is_observed_unit(raw: str | None) -> bool:
    return isinstance(raw, str) and bool(raw.strip()) and raw.strip().casefold() not in _UNIT_PLACEHOLDERS


def _invalid_pipe_columns(line: str, expected: int) -> bool:
    """Explicit tables preserve empty cells, not whitespace-like separators."""
    if "|" not in line:
        return False
    if re.search(r"\|[ \t]*\|", line):
        return True
    cells = [cell.strip() for cell in line.strip().split("|")]
    if cells and not cells[0]:
        cells.pop(0)
    if cells and not cells[-1]:
        cells.pop()
    # One pipe may simply be a legacy label/value separator, not a table.
    if line.count("|") <= 1 or len(cells) <= 1:
        return False
    return len(cells) != expected or not all(cells)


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


@dataclass(frozen=True)
class ParsedDocument:
    """Request-local draft rows and optional physical extraction sidecar.

    Ordinary rows and explicit page-bounded blocks are unverified drafts;
    no page assignment or authenticity is asserted for the rows.
    """
    values: tuple[ParsedValue, ...]
    pages: DocumentText | None


class ReportParser:
    def __init__(self, ocr: OcrBackend, *, number_format: NumberFormat = "dot_only") -> None:
        self._ocr = ocr
        self._number_format = number_format
        self.last_document_date: DateCandidate | None = None

    def parse(self, file_bytes: bytes, mime_type: str) -> list[ParsedValue]:
        """Compatibility API: existing list of draft rows, optional bounded layouts."""
        return list(self.parse_with_pages(file_bytes, mime_type).values)

    def parse_with_pages(self, file_bytes: bytes, mime_type: str) -> ParsedDocument:
        """One extraction, returning exact physical pages only when provided.

        Legacy backends remain valid but supply no page provenance. An
        advertised malformed or mismatched sidecar fails closed; never
        silently retry using another OCR backend or infer physical boundaries.
        """
        absent = object()
        declared = inspect.getattr_static(self._ocr, "extract_document", absent)
        try:
            extraction = getattr(self._ocr, "extract_document")
        except AttributeError:
            # getattr(default) alone would hide a declared descriptor whose
            # accessor failed, silently pretending this is a flat backend.
            if declared is not absent:
                raise ValueError("Malformed page extraction interface") from None
            extraction = absent
        except Exception:
            raise ValueError("Malformed page extraction interface") from None
        pages = None
        if extraction is not absent:
            if not callable(extraction):
                raise ValueError("Malformed page extraction interface")
            pages = extraction(file_bytes, mime_type)
            if type(pages) is not DocumentText or pages.mime_type != mime_type:
                raise ValueError("Malformed or mismatched page extraction result")
            pages.__post_init__()
            raw_text = pages.flat_text
        else:
            raw_text = self._ocr.extract_text(file_bytes, mime_type)
        cleaned = self._clean_text(raw_text)
        if pages is None:
            doc_date = self._document_header_date(cleaned)
            self.last_document_date = doc_date
            values = self._extract_values(cleaned, doc_date=doc_date)
        else:
            # Never reuse an aggregate date across physical pages/requests.
            self.last_document_date = None
            masked, extra_rows, page_breaks, page_contexts = self._page_layout(pages)
            values = self._extract_values(masked, extra_rows=extra_rows,
                                          page_breaks=page_breaks, page_contexts=page_contexts,
                                          infer_document_date=False)
        logger.info("Parser extracted %d values from report", len(values))
        return ParsedDocument(tuple(values), pages)

    def _clean_text(self, text: str) -> str:
        # Preserve physical rows across Windows/legacy OCR line endings.
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n")
        # Normalise whitespace runs and remove zero-width chars
        text = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", text)
        text = re.sub(r"[ \t]+", " ", text)
        return text

    @staticmethod
    def _document_header_date(text: str) -> DateCandidate | None:
        # Only complete explicitly labelled header lines (possibly multiple
        # co-located date segments) can provide a document date. A malformed
        # header invalidates fallback instead of selecting another field.
        # Stop at the first recognized measurement row.
        header = []
        for line in text.split("\n"):
            if LEDGER_HEADER.fullmatch(line) or any(pp.pattern.match(line) for pp in ALL_PATTERNS):
                break
            if _HEADER_PREFIX.match(line.lstrip()):
                candidates = _header_line_candidates(line)
                if not candidates:
                    return None
                header.extend(candidates)
        return _unambiguous_ranked_date(header)

    def _block_rows(self, block: ExplicitBlock, page_date: DateCandidate | None = None) -> list[tuple[ParsedValue, str | None]]:
        # Literal cell grammar only. No normalization across source cells or
        # inference of missing/ambiguous values, units, ranges or dates.
        date_iso = None
        date_reason = None
        if block.date_text is not None:
            syntax = (re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", block.date_text)
                      or re.fullmatch(r"[0-9]{1,2}([/.-])[0-9]{1,2}\1[0-9]{4}", block.date_text))
            date = parse_date_string(block.date_text) if syntax else None
            if date is None:
                date_reason = "invalid_explicit_block_date"
            else:
                date_iso = date.isoformat()
        chosen_date = page_date if block.explicit_labeled and block.date_text is None else None
        if chosen_date:
            date_iso=chosen_date.date_iso
        invalid = date_reason is not None
        rows = []
        for cell in block.cells:
            numeric = _to_decimal(cell.value, self._number_format)
            unit = cell.unit if (
                len(cell.unit) <= 100
                and re.fullmatch(r"[A-Za-zµμ/%][\w/%µμ]*", cell.unit)
                and is_observed_unit(cell.unit)
                and not (len(cell.unit)>1 and cell.unit[0].casefold() in {"e","x","/"} and cell.unit[1].isnumeric())
            ) else None
            interval = re.fullmatch(
                r"([\[(]?)[ \t]*([0-9][0-9.,]*)[ \t]*(?:-|–|to)[ \t]*([0-9][0-9.,]*)[ \t]*([\])]?)",
                cell.interval, re.IGNORECASE,
            )
            low=high=None
            if len(cell.interval) <= 200 and interval and (interval[1],interval[4]) in {("",""),("(",")"),("[","]")}:
                low=_to_decimal(interval[2], self._number_format)
                high=_to_decimal(interval[3], self._number_format)
                if low is None or high is None or low>high:
                    low=high=None
            if numeric is None or unit is None or low is None or high is None:
                invalid=True
            rows.append((ParsedValue(
                test_name=cell.pattern.test_name, panel=cell.pattern.panel,
                value_numeric=numeric, value_text=None, unit=unit,
                reference_range_low=low, reference_range_high=high,
                reference_range_text=cell.interval if len(cell.interval)<=200 else None,
                date_of_test=date_iso, date_type=(chosen_date.date_type.value if chosen_date else "test") if date_iso else None,
                date_confidence=(chosen_date.confidence if chosen_date else CONFIDENCE_BY_TYPE[SemanticDateType.TEST]) if date_iso else None,
                source_provenance=_page_date_provenance(chosen_date) if chosen_date else None,
                source_row=block.raw_source,
            ), cell.value if len(cell.value)<=200 else None))
        # A block is one layout hypothesis. One invalid cell must not produce
        # a mixture of inferred numeric values and unresolved neighbours.
        if invalid:
            for row,raw in rows:
                row.value_numeric=None
                row.value_text=raw
                row.review_reason=date_reason or "ambiguous_block_cells"
        return rows

    def _page_layout(self, document: DocumentText):
        pieces = []
        extra_rows = []
        breaks = set()
        contexts = {}
        offset = 0
        for page in document.pages:
            breaks.add(offset)
            blocks=scan_page_blocks(page)
            page_date=_page_header_context(page,blocks)
            contexts[offset]=page_date
            lines = self._clean_text(page.text).split("\n")
            separators = re.split(r"(\r\n|[\r\n\f])", page.text)[1::2]
            ff_index=next((i for i,sep in enumerate(separators) if sep=="\f"),len(lines))
            for block in blocks:
                # Ordinary grammar must not inspect a consumed block row.
                # Internal boundary text is never surfaced as source evidence.
                lines[block.start_line:block.end_line] = ["[internal block boundary]"] + [""]*(block.end_line-block.start_line-1)
                position=offset+sum(len(line)+1 for line in lines[:block.start_line])
                extra_rows.extend((position,row,raw) for row,raw in self._block_rows(block,page_date if block.start_line<=ff_index else None))
            # A raw form-feed is an internal barrier, NOT an invented
            # physical page record. Preserve its reset location after masking.
            position=offset
            for i,line in enumerate(lines):
                position+=len(line)+1
                if i<len(separators) and separators[i]=="\f":
                    breaks.add(position)
            piece="\n".join(lines)
            pieces.append(piece)
            offset += len(piece)+1
        return "\n".join(pieces), extra_rows, breaks, contexts

    def _extract_values(
        self, text: str, doc_date: DateCandidate | None = None, *,
        extra_rows=(), page_breaks=frozenset(), page_contexts=None, infer_document_date: bool = True,
    ) -> list[ParsedValue]:
        if doc_date is None and infer_document_date:
            doc_date = self._document_header_date(text)

        # Header context is explicit and local. No cross-line value joins.
        # In a dated ledger, reject incomplete or unlabeled date-column rows;
        # do not fall back to the ordinary parser and interpret a date prefix.
        matches = []
        ledger = False
        start = 0
        active_context = None
        context_by_position = {}
        for physical in text.splitlines(keepends=True):
            if start in page_breaks:
                ledger = False
                active_context = page_contexts.get(start) if page_contexts else None
            if active_context is not None:
                context_by_position[start]=active_context
            line = physical.removesuffix("\n")
            if LEDGER_HEADER.fullmatch(line):
                ledger = True
            elif ledger and not line.strip():
                pass
            elif _invalid_pipe_columns(line, 5 if ledger else 4):
                # A supported label may still be reviewable, but never
                # assign any value, unit, reference or date from shifted cells.
                # Only the complete explicit analyte cell can identify an
                # unresolved row. A prefix alias could mislabel Transferrin
                # Saturation as Transferrin or Clearance as Creatinine.
                cells = [cell.strip() for cell in line.strip().split("|")]
                if cells and not cells[0]:
                    cells.pop(0)
                label = cells[0] if cells else ""
                exact = [pp for pp in ALL_PATTERNS if label and pp.label_pattern.fullmatch(label)]
                if len(exact) == 1:
                    matches.append((start, exact[0], None, False))
            elif ledger:
                dated = [(pp, pp.dated_pattern.match(text, start)) for pp in ALL_PATTERNS]
                dated = [(pp, match) for pp, match in dated if match is not None]
                if dated:
                    matches.extend((start, pp, match, True) for pp, match in dated)
                elif not (LEDGER_LIKE.match(line) or any(pp.label_pattern.match(line) for pp in ALL_PATTERNS)):
                    ledger = False
            else:
                # Date-column-looking rows without the explicit header are
                # outside this narrow layout, even if a numeric prefix fits.
                if not LEDGER_LIKE.match(line):
                    for pp in ALL_PATTERNS:
                        m = pp.pattern.match(text, start)
                        if m is not None:
                            matches.append((start, pp, m, False))
            start += len(physical)
        positioned = list(extra_rows)
        for match_start, pp, match, is_dated in matches:
            if match is None:
                line_end = text.find("\n", match_start)
                if line_end < 0:
                    line_end = len(text)
                line_text = text[match_start:line_end]
                positioned.append((match_start, ParsedValue(
                    test_name=pp.test_name, panel=pp.panel,
                    value_numeric=None, value_text=None, unit=None,
                    reference_range_low=None, reference_range_high=None,
                    reference_range_text=None,
                    source_row=line_text if len(line_text) <= 500 else None,
                    review_reason="ambiguous_or_empty_pipe_cells",
                ), None))
                continue
            if is_dated:
                row_date_str, val_str, unit_str, ref_low_str, ref_high_str = match.groups()
            else:
                row_date_str = None
                val_str, unit_str, ref_low_str, ref_high_str = match.groups()
            val_numeric = _to_decimal(val_str, self._number_format)
            low = _to_decimal(ref_low_str, self._number_format)
            high = _to_decimal(ref_high_str, self._number_format)

            # Partial/ambiguous/inverted bounds must not imply a normal result.
            if is_dated:
                balanced = True
            elif ref_low_str is not None and ref_high_str is not None:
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
            unresolved_row_tail = False
            if tail and not (date_tail and extract_line_observation_date(tail)):
                if page_contexts is not None and date_tail:
                    reason = reason or "invalid_explicit_observation_date"
                else:
                    unresolved_row_tail = True
                    val_numeric = None
                    reason = "unresolved_numeric_row_tail"
            if unit_str and len(unit_str) > 1 and unit_str[0].casefold() in {"e", "x", "/"} and unit_str[1].isnumeric():
                unresolved_row_tail = True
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
            if not is_observed_unit(unit_str):
                unit_str = None
                val_numeric = None
                reason = reason or "missing_unit"
            inherited_context = None
            if row_date_str is not None:
                consistent_date_syntax = (
                    re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", row_date_str)
                    or re.fullmatch(r"[0-9]{1,2}([/.-])[0-9]{1,2}\1[0-9]{4}", row_date_str)
                )
                row_date = parse_date_string(row_date_str) if consistent_date_syntax else None
                if row_date is None:
                    chosen_date = None
                    val_numeric = None
                    reason = "invalid_explicit_date"
                else:
                    chosen_date = DateCandidate(row_date, row_date.isoformat(),
                        SemanticDateType.TEST, CONFIDENCE_BY_TYPE[SemanticDateType.TEST],
                        row_date_str, label_text="Test date column")
            elif re.search(_DATE_LABEL, line_text, re.IGNORECASE):
                # Explicit but invalid row dates must remain unknown.
                if page_contexts is None:
                    chosen_date = _unambiguous_explicit_date(line_text)
                else:
                    explicit = _page_date_candidates(tail) if date_tail else None
                    chosen_date = _unambiguous_ranked_date([c for c in explicit or [] if c.date_type in _OBSERVATION_HEADER_TYPES])
                    if chosen_date is None:
                        reason = reason or "invalid_explicit_observation_date"
            elif page_contexts is not None and unresolved_row_tail:
                # Unsupported own-date fields or ambiguous trailing tokens
                # cannot inherit an earlier date or falsely claim its source.
                chosen_date = None
            else:
                inherited_context=context_by_position.get(match_start)
                chosen_date = inherited_context if page_contexts is not None else doc_date
            date_iso = chosen_date.date_iso if chosen_date else None
            date_type = (
                chosen_date.date_type.value
                if chosen_date and hasattr(chosen_date.date_type, "value")
                else str(chosen_date.date_type) if chosen_date else None
            )
            date_conf = chosen_date.confidence if chosen_date else None
            positioned.append((match_start, ParsedValue(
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
                source_provenance=_page_date_provenance(inherited_context) if inherited_context else None,
            ), val_str))

        # Stable physical order (including explicit column order at the
        # same block position), then one shared contradiction pass.
        rows = [(row,raw) for _,row,raw in sorted(positioned,key=lambda entry:entry[0])]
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
            row.value_text = raw if raw is not None and len(raw) <= 200 else None
            row.review_reason = "conflicting_repeated_measurement"
        results = [row for row, _ in rows]
        return results
