"""Find numbers in text and compare them, across French, English and Arabic notations.

Used to check, without an LLM, that every figure in the report exists in its cited evidence.
"""

import re
from collections.abc import Iterable

from pydantic import BaseModel

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬", "0123456789.,")
_SCALES = {
    1e3: ("thousand", "mille", "k", "ألف", "الف", "آلاف"),
    1e6: ("million", "millions", "mn", "m", "مليون", "ملايين"),
    1e9: ("billion", "billions", "bn", "milliard", "milliards", "md", "mds", "مليار", "مليارات"),
    1e12: ("trillion", "trillions", "تريليون"),
}
_SCALE_OF = {word: scale for scale, words in _SCALES.items() for word in words}
_NUMBER = re.compile(
    r"(?<![\w.,])[-+−]?(\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?|\d[\d.,]*\d|\d)"
    r"(?:[ \u00a0\u202f]?(" + "|".join(sorted(_SCALE_OF, key=len, reverse=True)) + r")\b)?",
    re.IGNORECASE,
)


class Number(BaseModel):
    text: str
    readings: list[tuple[float, float]]  # (value, rounding tolerance), when notation is ambiguous
    is_year: bool = False


def _readings(digits: str) -> list[tuple[float, float]]:
    """'1,234' may be 1234 or 1.234: both readings are kept."""
    digits = re.sub(r"[ \u00a0\u202f]", "", digits)
    options: set[str] = set()
    if re.fullmatch(r"\d+", digits):
        options.add(digits)
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", digits):
        options.add(digits.replace(",", ""))
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", digits):
        options.add(digits.replace(".", "").replace(",", "."))
    if re.fullmatch(r"\d+[.,]\d+", digits):
        options.add(digits.replace(",", "."))
    result = []
    for option in sorted(options):
        decimals = len(option.partition(".")[2])
        result.append((float(option), 0.5 * 10**-decimals))
    return result


def find_numbers(text: str) -> list[Number]:
    text = text.translate(_ARABIC_DIGITS)
    found = []
    for match in _NUMBER.finditer(text):
        digits, word = match.groups()
        scale = _SCALE_OF.get((word or "").lower(), 1.0)
        readings = [(v * scale, tol * scale) for v, tol in _readings(digits)]
        if readings:
            is_year = not word and bool(re.fullmatch(r"(19|20)\d\d", digits))
            found.append(Number(text=match.group(0).strip(), readings=readings, is_year=is_year))
    return found


def matches(number: Number, value: float) -> bool:
    """True if `value` could be written as `number` after rounding, whatever its sign."""
    return any(
        abs(abs(v) - abs(value)) <= tol * 1.0001 + abs(v) * 1e-9 for v, tol in number.readings
    )


def unsupported_numbers(text: str, evidence: str, values: Iterable[float] = ()) -> list[str]:
    """The figures of `text` that are neither in the evidence text nor among `values`."""
    known = [v for n in find_numbers(evidence) for v, _ in n.readings]
    known += [x for v in values for x in (v, v * 100)]  # a ratio may be written as a percentage
    missing = []
    for number in find_numbers(text):
        small = all(v <= 10 and v == int(v) for v, _ in number.readings)  # "two of the 3 leaders"
        if not small and not any(matches(number, v) for v in known):
            missing.append(number.text)
    return missing
