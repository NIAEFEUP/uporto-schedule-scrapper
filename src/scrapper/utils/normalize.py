# -*- coding: utf-8 -*-
"""Value normalization shared by the spiders.

The tts backend ingests this dump as-is, so every guarantee it relies on
(`ects` numeric, `course_unit_year` within 1..6, no stray whitespace,
`course_type` in the degree-cycle vocabulary) is enforced here at the
source instead of being repaired downstream (NIAEFEUP/tts#1007).
"""

import math
import re
from urllib.parse import urlparse, parse_qs

# Sigarra degree-cycle codes (pv_tipo_cur_sigla) the catalog tracks.
# Non-degree offerings (FL, UFC, EA, EG, ...) are skipped by the spiders.
DEGREE_COURSE_TYPES = frozenset(("L", "MI", "M", "D"))

# First integer found in the cell: "1" or "1-2" both yield 1.
_COURSE_UNIT_YEAR_RE = re.compile(r"(\d{1,2})")

# 'Ocorrência: 2026/2027 - 1S' -> (2026, '1S')
_OCCURRENCE_RE = re.compile(
    r"Ocorr[êe]ncia:\s*(\d{4})\s*/\s*\d{4}\s*-\s*([A-Z0-9]+)")

_SEMESTER_BY_PERIOD = {
    "1S": 1, "1T": 1, "2T": 1,
    "2S": 2, "3T": 2, "4T": 2,
    # Annual units emit a single row, pinned to semester 1. Accepted
    # product decision (review on NIAEFEUP/uporto-schedule-scrapper#155):
    # the tts CourseUnit.semester column is a 1|2 scalar and Occurrence's
    # (id, year) PK forbids two rows per annual unit, and the pre-v4
    # extractor already collapsed annual units to one row -- so annual
    # UCs appear in the semester-1 view only, as they always have. A
    # per-semester representation would be a tts contract change.
    "A": 1,
}


def clean_text(value):
    """Trim stray whitespace and non-breaking spaces. Empty -> None."""
    if value is None:
        return None
    text = str(value).replace("\xa0", " ").strip()
    return text if text else None


def parse_ects(value):
    """Parse Sigarra credits into a float: '6' -> 6.0, '4,5' -> 4.5.

    Returns None when the cell is missing or not a number: the caller
    skips the row instead of guessing a credit weight.
    """
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    text = str(value).replace("\xa0", "").strip()
    if text in ("", "-", "--", "nan", "NaN", "None"):
        return None
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def parse_course_unit_year(value):
    """Parse the curricular year ('Anos Curriculares') into an int in 1..6.

    Ranges such as '1-2' collapse to their first year. Returns None when
    nothing valid can be extracted.
    """
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    match = _COURSE_UNIT_YEAR_RE.search(str(value).replace("\xa0", ""))
    if match is None:
        return None
    year = int(match.group(1))
    return year if 1 <= year <= 6 else None


def normalize_course_type(value):
    """Map a Sigarra pv_tipo_cur_sigla to the degree-cycle vocabulary."""
    if value is None:
        return None
    code = str(value).strip().upper()
    return code if code in DEGREE_COURSE_TYPES else None


def parse_occurrence_period(value):
    """Parse an occurrence header into (academic_year, period).

    'Ocorrência: 2026/2027 - 1S' -> (2026, '1S'). Returns (None, None)
    when the header is missing or malformed.
    """
    match = _OCCURRENCE_RE.search(str(value or ""))
    if match is None:
        return None, None
    return int(match.group(1)), match.group(2)


def semester_from_period(period):
    """Map a Sigarra period to a 1|2 semester.

    Trimesters fold into the semester they start in; annual ('A') units
    emit a single row pinned to semester 1; anything else (e.g. 'SP', no
    edition this year) returns None and the row is skipped.
    """
    return _SEMESTER_BY_PERIOD.get(period)


def query_param(url, name):
    """Extract a query-string parameter from a (possibly relative) URL."""
    if not url:
        return None
    values = parse_qs(urlparse(url).query).get(name)
    if not values:
        return None
    return values[0].strip() or None
