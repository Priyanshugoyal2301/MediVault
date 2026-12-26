"""
ai-service/parsers/patterns.py

Regex patterns for extracting structured values from lab report text.
Covers the four MVP-required panels: CBC, lipid profile, thyroid, HbA1c.

Pattern design principles:
- Case-insensitive.
- Handles common Indian lab report formats:
    * "TestName : value unit (ref: low-high)"
    * Table format: "TestName | value | unit | ref range"
    * Variations in spacing, colon vs tab, comma vs period for decimals.
- value_numeric group: captures the numeric result.
- unit group: captures the unit string.
- ref_low / ref_high groups: capture reference range bounds when present.
  ref_text: captures the raw reference range string as fallback.

Each entry in PANEL_PATTERNS is:
  (panel_name, canonical_test_name, compiled_regex)
"""

import re
from dataclasses import dataclass
from typing import Pattern


@dataclass(frozen=True)
class PanelPattern:
    panel: str
    test_name: str
    pattern: Pattern[str]
    dated_pattern: Pattern[str]
    label_pattern: Pattern[str]


# Explicit ledger columns only; date must be an actual adjacent column.
# A single pipe may separate fields, but repeated/empty pipe cells are not
# silently collapsed into a complete measurement.
_LEDGER_SEPARATOR = r"(?:[ \t]+|[ \t]*\|[ \t]*)"
_LEDGER_DATE = r"([0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}[/.-][0-9]{1,2}[/.-][0-9]{4})"
LEDGER_HEADER = re.compile(
    r"^[ \t]*(?:\|[ \t]*)?(?:Measurement|Analyte|Test)" + _LEDGER_SEPARATOR
    + r"(?:Test date|Observation date)" + _LEDGER_SEPARATOR
    + r"(?:Result|Value)" + _LEDGER_SEPARATOR + r"(?:Unit|Units)"
    + _LEDGER_SEPARATOR + r"(?:Interval|Reference range)[ \t]*(?:\|[ \t]*)?$",
    re.IGNORECASE,
)
LEDGER_LIKE = re.compile(
    r"^[ \t]*(?:\|[ \t]*)?[A-Za-z][A-Za-z /()-]{0,80}"
    + _LEDGER_SEPARATOR + _LEDGER_DATE + r"(?=[ \t|]|$)",
    re.IGNORECASE,
)


# Keep fields on one physical OCR line. Never capture a suffix of a
# different analyte or split a malformed numeric token into a valid prefix.
_NUM = r"([0-9][0-9.,]*)(?![\w.,+-])"
_REF_LOW = r"([0-9][0-9.,]*)(?![\w.,+])"
_UNIT = r"([A-Za-zµμ/%][\w/%µμ]*)"
_SEP = r"[ \t:|=]+"
_COL = r"[ \t|]"


def _build(panel: str, name: str, aliases: list[str]) -> PanelPattern:
    """Recognize a supported label at the start of a physical table row."""
    alt = "|".join(re.escape(a) for a in aliases)
    raw = (
        rf"^[ \t|]*(?:{alt}){_SEP}{_NUM}"
        rf"(?:{_COL}+{_UNIT})?"
        rf"(?:{_COL}*[\[(]?[ \t]*"
        + _REF_LOW + r"[ \t]*(?:-|–|to)[ \t]*" + _NUM
        + r"[ \t]*[\])]?)?"
    )
    dated = (
        rf"^[ \t]*(?:\|[ \t]*)?(?:{alt}){_LEDGER_SEPARATOR}{_LEDGER_DATE}"
        rf"{_LEDGER_SEPARATOR}{_NUM}{_LEDGER_SEPARATOR}{_UNIT}"
        rf"{_LEDGER_SEPARATOR}{_REF_LOW}[ \t]*(?:-|–|to)[ \t]*{_NUM}"
        r"[ \t]*(?:\|[ \t]*)?$"
    )
    return PanelPattern(
        panel, name, re.compile(raw, re.IGNORECASE | re.MULTILINE),
        re.compile(dated, re.IGNORECASE | re.MULTILINE),
        re.compile(rf"^[ \t|]*(?:{alt})(?=[ \t:|=]|$)", re.IGNORECASE),
    )


# ---------------------------------------------------------------------------
# CBC panel
# ---------------------------------------------------------------------------
_CBC = "CBC"
CBC_PATTERNS: list[PanelPattern] = [
    _build(_CBC, "Haemoglobin",      [
        "haemoglobin (hb)", "hemoglobin (hb)", "haemoglobin", "hemoglobin",
        "hb.", "hgb", "hb",
    ]),
    _build(_CBC, "WBC",              [
        "total leucocyte count", "total leukocyte count", "total wbc count",
        "white blood cells", "white blood cell", "leukocytes", "leucocytes",
        "wbc", "tlc",
    ]),
    _build(_CBC, "RBC",              ["rbc", "red blood cell", "red blood cells", "erythrocytes", "total rbc count"]),
    _build(_CBC, "Platelets",        [
        "platelet count", "plt. count", "plt count", "platelets", "plt", "thrombocytes",
    ]),
    _build(_CBC, "Hematocrit",       ["hematocrit", "haematocrit", "hct", "pcv", "packed cell volume"]),
    _build(_CBC, "MCV",              ["mcv", "mean corpuscular volume"]),
    _build(_CBC, "MCH",              ["mch", "mean corpuscular haemoglobin", "mean corpuscular hemoglobin"]),
    _build(_CBC, "MCHC",             ["mchc", "mean corpuscular haemoglobin concentration", "mean corpuscular hemoglobin concentration"]),
    _build(_CBC, "Neutrophils",      ["neutrophils", "neutrophil", "neut", "segs", "segmented neutrophils"]),
    _build(_CBC, "Lymphocytes",      ["lymphocytes", "lymphocyte", "lymph"]),
    _build(_CBC, "Monocytes",        ["monocytes", "monocyte", "mono"]),
    _build(_CBC, "Eosinophils",      ["eosinophils", "eosinophil", "eos"]),
    _build(_CBC, "Basophils",        ["basophils", "basophil", "baso"]),
]

# ---------------------------------------------------------------------------
# Lipid profile panel
# ---------------------------------------------------------------------------
_LIP = "Lipid Profile"
LIPID_PATTERNS: list[PanelPattern] = [
    _build(_LIP, "Total Cholesterol",  [
        "serum cholesterol", "cholesterol total", "total cholesterol", "cholesterol",
    ]),
    _build(_LIP, "LDL Cholesterol",    [
        "ldl cholesterol", "ldl-c", "low density lipoprotein", "ldl",
    ]),
    _build(_LIP, "HDL Cholesterol",    [
        "h.d.l. cholesterol", "hdl cholesterol", "hdl-c",
        "high density lipoprotein", "hdl",
    ]),
    _build(_LIP, "Triglycerides",      ["triglycerides", "triglyceride", "tg", "trigs"]),
    _build(_LIP, "VLDL Cholesterol",   ["vldl cholesterol", "vldl-c", "vldl", "very low density lipoprotein"]),
    _build(_LIP, "Non-HDL Cholesterol",["non-hdl cholesterol", "non hdl cholesterol", "non hdl", "non-hdl", "non hdl"]),
    _build(_LIP, "TC/HDL Ratio",       ["tc/hdl", "cholesterol/hdl ratio", "total cholesterol/hdl"]),
]

# ---------------------------------------------------------------------------
# Thyroid panel
# ---------------------------------------------------------------------------
_THY = "Thyroid"
THYROID_PATTERNS: list[PanelPattern] = [
    _build(_THY, "TSH",     [
        "tsh(ultrasensitive)", "tsh (ultrasensitive)", "thyroid stimulating hormone",
        "thyrotropin", "tsh",
    ]),
    _build(_THY, "T3",      ["t3", "triiodothyronine", "total t3", "serum t3"]),
    _build(_THY, "T4",      ["t4", "thyroxine", "total t4", "serum t4"]),
    _build(_THY, "Free T3", ["free t3", "ft3", "free triiodothyronine"]),
    _build(_THY, "Free T4", ["free t4", "ft4", "free thyroxine"]),
]

# ---------------------------------------------------------------------------
# HbA1c panel
# ---------------------------------------------------------------------------
_A1C = "HbA1c"
HBA1C_PATTERNS: list[PanelPattern] = [
    _build(_A1C, "HbA1c", [
        "glycosylated hemoglobin (hba1c)", "glycosylated haemoglobin (hba1c)",
        "glycated haemoglobin", "glycated hemoglobin",
        "glycosylated haemoglobin", "glycosylated hemoglobin",
        "hb a1c", "hba1c", "a1c",
    ]),
    _build(_A1C, "eAG (Est. Avg Glucose)", [
        "estimated average glucose (eag)", "estimated average glucose", "eag",
    ]),
]

# Explicit transcription vocabulary only; no reference ranges, clinical
# equivalences, broad acronym expansion, or inferred unit conversions.
CHEMISTRY_PATTERNS: list[PanelPattern] = [
    _build("Chemistry", "Glucose", ["glucose"]),
    _build("Electrolytes", "Sodium", ["sodium", "serum sodium"]),
    _build("Electrolytes", "Potassium", ["potassium", "serum potassium"]),
    _build("Electrolytes", "Chloride", ["chloride", "serum chloride"]),
    _build("Chemistry", "Calcium", ["calcium", "serum calcium"]),
    _build("Chemistry", "Magnesium", ["magnesium", "serum magnesium"]),
    _build("Chemistry", "Phosphate", ["phosphate", "serum phosphate"]),
    _build("Renal", "Urea", ["urea", "serum urea"]),
    _build("Renal", "Creatinine", ["creatinine", "serum creatinine"]),
    _build("Renal", "Uric Acid", ["uric acid", "serum uric acid"]),
    _build("Liver Chemistry", "Total Protein", ["total protein", "protein total"]),
    _build("Liver Chemistry", "Albumin", ["albumin", "serum albumin"]),
    _build("Liver Chemistry", "Globulin", ["globulin", "serum globulin"]),
    _build("Liver Chemistry", "Alkaline Phosphatase", ["alkaline phosphatase"]),
    _build("Liver Chemistry", "Alanine Aminotransferase", ["alanine aminotransferase"]),
    _build("Liver Chemistry", "Aspartate Aminotransferase", ["aspartate aminotransferase"]),
    _build("Liver Chemistry", "Bilirubin Total", ["total bilirubin", "bilirubin total"]),
    _build("Liver Chemistry", "Bilirubin Direct", ["direct bilirubin", "bilirubin direct"]),
    _build("Iron Studies", "Iron", ["iron", "serum iron"]),
    _build("Iron Studies", "Ferritin", ["ferritin", "serum ferritin"]),
    _build("Iron Studies", "Transferrin", ["transferrin", "serum transferrin"]),
    _build("Iron Studies", "Transferrin Saturation", ["transferrin saturation"]),
    _build("Muscle Chemistry", "Creatine Kinase", ["creatine kinase"]),
]

# ---------------------------------------------------------------------------
# Combined list — parser iterates this in order
# ---------------------------------------------------------------------------
ALL_PATTERNS: list[PanelPattern] = (
    CBC_PATTERNS + LIPID_PATTERNS + THYROID_PATTERNS + HBA1C_PATTERNS + CHEMISTRY_PATTERNS
)
