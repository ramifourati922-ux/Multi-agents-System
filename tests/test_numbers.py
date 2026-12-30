import pytest

from core.numbers import find_numbers, unsupported_numbers


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("12,5 millions de dinars", 12.5e6),
        ("12.5 million dinars", 12.5e6),
        ("1 234 567 habitants", 1234567),
        ("1\u202f234\u202f567 habitants", 1234567),
        ("$1,234,567", 1234567),
        ("1.234.567,8", 1234567.8),
        ("3 milliards", 3e9),
        ("بلغ ١٢٫٥ مليون دينار", 12.5e6),
        ("8%", 8),
        ("USD 2bn", 2e9),
    ],
)
def test_notations(text, value):
    assert any(v == pytest.approx(value) for n in find_numbers(text) for v, _ in n.readings)


@pytest.mark.parametrize(
    ("sentence", "evidence", "missing"),
    [
        ("12.3 million people", "Population: 12348573", []),
        ("12,3 millions en 2025", "Tunisia, 2025: 12348573", []),
        ("12.9 million people", "Population: 12348573", ["12.9 million"]),
        ("a growth of 9%", "grew by 8% in 2023", []),  # small whole numbers are not checked
        ("a growth of 19%", "grew by 8% in 2023", ["19"]),
        ("in 2024", "in 2023", ["2024"]),
        ("the 3 leaders", "", []),
        ("1,234 shops", "1234 shops", []),
    ],
)
def test_unsupported_numbers(sentence, evidence, missing):
    assert unsupported_numbers(sentence, evidence) == missing


def test_calculated_ratio_may_be_a_percentage():
    assert unsupported_numbers("grew by 12.5%", "", [0.125]) == []
