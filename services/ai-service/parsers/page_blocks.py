"""Strict explicit page-local layout recognition; no column inference.

A recognized block contains literal fields from a single physical PageText
record. Structural ambiguity yields no block. This module neither guesses
numbers nor attributes a printed page number or authenticated source.
"""
from dataclasses import dataclass
import re

from ..ocr.base import PageText
from .patterns import ALL_PATTERNS, PanelPattern


@dataclass(frozen=True)
class BlockCell:
    pattern: PanelPattern
    value: str
    unit: str
    interval: str


@dataclass(frozen=True)
class ExplicitBlock:
    start_line: int
    end_line: int  # exclusive, in physical normalized line coordinates
    raw_source: str
    cells: tuple[BlockCell, ...]
    date_text: str | None = None


_FIELD = re.compile(r"^[ \t]*(?P<label>Result|Reading|Unit|Units|Interval|Test Date)[ \t]*:[ \t]*(?P<value>.*)$",re.IGNORECASE)
_CONTINUATION_FIELD = re.compile(r"^[ \t|]*(?:Reading|Result|Unit|Units|Interval|Test Date)(?=[ \t:|=]|$)", re.IGNORECASE)
_ANALYTE = re.compile(r"^[ \t]*Analyte[ \t]*:[ \t]*(?P<label>.+)$", re.IGNORECASE)
_EXPECTED_ROWS = ({"test"}, {"reading", "result"}, {"unit", "units"}, {"interval"})
_EXPECTED_VERTICAL = ({"result", "reading"}, {"unit", "units"}, {"interval"})


def _exact_label(label: str) -> PanelPattern | None:
    matches=[p for p in ALL_PATTERNS if label and p.label_pattern.fullmatch(label)]
    return matches[0] if len(matches)==1 else None


def _clean_cell(cell: str) -> str | None:
    # No hidden controls/line separators in an explicit cell.
    value=cell.strip(" \t")
    if not value or any(not c.isprintable() for c in value):
        return None
    return value


def _cells(line: str, delimiter: str) -> list[str] | None:
    # Use the literal delimiter from the original raw page, not collapsed
    # whitespace. A second delimiter family is unsupported.
    other="\t" if delimiter=="|" else "|"
    if other in line or delimiter not in line:
        return None
    text=line.strip(" ")
    if delimiter=="|":
        if text.startswith("|"):
            text=text[1:]
        if text.endswith("|"):
            text=text[:-1]
    parts=text.split(delimiter)
    out=[_clean_cell(part) for part in parts]
    if any(part is None for part in out):
        return None
    return [part for part in out if part is not None]


def _adjacent(separators: list[str], start: int, end: int) -> bool:
    # Form feed is a hard internal barrier even inside a physical record.
    return all(s in {"\r","\n","\r\n"} for s in separators[start:end-1])


def _source(lines: list[str], separators: list[str], start: int, end: int) -> str:
    return "".join(lines[i]+(separators[i] if i<end-1 else "") for i in range(start,end))


def _transposed(lines: list[str], separators: list[str], start: int) -> ExplicitBlock | None:
    end=start+4
    if end>len(lines) or not _adjacent(separators,start,end):
        return None
    delimiter="|" if "|" in lines[start] else "\t" if "\t" in lines[start] else None
    if delimiter is None:
        return None
    rows=[_cells(line,delimiter) for line in lines[start:end]]
    if any(row is None for row in rows):
        return None
    labels, readings, units, intervals=rows
    if any(row[0].casefold() not in expected for row,expected in zip(rows,_EXPECTED_ROWS)):
        return None
    count=len(labels)-1
    if not 1<=count<=8 or any(len(row)!=count+1 for row in rows):
        return None
    patterns=[_exact_label(label) for label in labels[1:]]
    if any(p is None for p in patterns) or len({p.test_name for p in patterns})!=count:
        return None
    # Do not silently ignore an immediately repeated field row.
    if end<len(lines) and _adjacent(separators,start,end+1):
        if _CONTINUATION_FIELD.match(lines[end]):
            return None
    raw=_source(lines,separators,start,end)
    if len(raw)>500:
        return None
    cells=tuple(BlockCell(pattern,value,unit,interval) for pattern,value,unit,interval in zip(patterns,readings[1:],units[1:],intervals[1:]))
    return ExplicitBlock(start,end,raw,cells)


def _vertical(lines: list[str], separators: list[str], start: int) -> ExplicitBlock | None:
    end=start+4
    if end>len(lines) or not _adjacent(separators,start,end):
        return None
    explicit=_ANALYTE.fullmatch(lines[start])
    label=_clean_cell(explicit["label"] if explicit else lines[start])
    pattern=_exact_label(label) if label else None
    if pattern is None:
        return None
    fields=[_FIELD.fullmatch(line) for line in lines[start+1:end]]
    if any(field is None for field in fields):
        return None
    if any(field["label"].casefold() not in expected for field,expected in zip(fields,_EXPECTED_VERTICAL)):
        return None
    values=[_clean_cell(field["value"]) for field in fields]
    if any(value is None for value in values):
        return None
    date_text=None
    if end<len(lines) and _adjacent(separators,start,end+1):
        optional=_FIELD.fullmatch(lines[end])
        if optional is not None:
            if optional["label"].casefold()!="test date":
                return None
            date_text=_clean_cell(optional["value"])
            if date_text is None:
                return None
            end+=1
            if end<len(lines) and _adjacent(separators,start,end+1) and _CONTINUATION_FIELD.match(lines[end]):
                return None
        elif _CONTINUATION_FIELD.match(lines[end]):
            return None
    raw=_source(lines,separators,start,end)
    if len(raw)>500:
        return None
    return ExplicitBlock(start,end,raw,(BlockCell(pattern,*values),),date_text)


def scan_page_blocks(page: PageText) -> tuple[ExplicitBlock, ...]:
    """Recognize only explicit same-page blocks; no flat-text capability."""
    if type(page) is not PageText:
        raise ValueError("Physical page record required")
    page.__post_init__()
    parts=re.split(r"(\r\n|[\r\n\f])",page.text)
    lines=parts[::2]
    separators=parts[1::2]
    blocks=[]
    pos=0
    while pos<len(lines):
        block=_transposed(lines,separators,pos) or _vertical(lines,separators,pos)
        if block is not None:
            blocks.append(block)
            pos=block.end_line
        else:
            pos+=1
    return tuple(blocks)



def possible_block_start(line: str) -> bool:
    """A conservative header-scan stop, not a positive block recognition."""
    if re.match(r"^[ \t|]*Analyte(?=[ \t:|=]|$)", line, re.IGNORECASE):
        return True
    # An empty explicit Test opener is a possible truncated table header,
    # not an ordinary semantic Test Date or TEST ONLY notice.
    if re.fullmatch(r"[ \t|]*Test[ \t]*[:=|]?[ \t]*",line,re.IGNORECASE):
        return True
    # Even unsupported/malformed vertical or transposed fields signal that
    # any following Test Date may be block-local. Explicit Result Date is
    # a distinct semantic header, not a Result field.
    if re.match(r"^[ \t|]*(?:Result(?![ \t]+Date(?=[ \t:|=]|$))|Reading|Unit|Units|Interval)"
                r"(?=[ \t:|=]|$)", line, re.IGNORECASE):
        return True
    cleaned = _clean_cell(line)
    if cleaned and _exact_label(cleaned):
        return True
    for delimiter in ("|", "\t"):
        if delimiter in line:
            text = line.strip(" ")
            if delimiter == "|" and text.startswith("|"):
                text = text[1:]
            if text.split(delimiter,1)[0].strip().casefold()=="test":
                return True
    # A collapsed whitespace table is unsupported; a known label after
    # 'Test' still stops document-wide date inference, not column parsing.
    prefix = re.match(r"^[ \t]*Test[ \t]+(.+)$",line,re.IGNORECASE)
    return bool(prefix and not re.match(r"(?:date|only)(?=[ \t:|=]|$)", prefix[1], re.IGNORECASE))
