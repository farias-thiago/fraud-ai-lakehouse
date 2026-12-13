import pytest

from fraud_lakehouse.disputes import format_amount, written_value
from fraud_lakehouse.llm.amounts import parse_amount


@pytest.mark.parametrize(
    ("text", "lang", "expected"),
    [
        ("$9,839.64", "en", 9839.64),
        ("9839.64", "en", 9839.64),
        ("about 9.8k", "en", 9800.0),
        ("about 10000.0k", "en", 10_000_000.0),
        ("138.373,64", "es", 138373.64),
        ("537.539,57", "es", 537539.57),
        ("9 839,64", "fr", 9839.64),
        ("3.191.058,32", "de", 3191058.32),
        ("unos 10 mil", "es", 10_000.0),
        ("unos 4009 mil", "es", 4_009_000.0),
        ("environ 285 mille", "fr", 285_000.0),
        ("ungefähr 325 Tausend", "de", 325_000.0),
        ("0,00", "es", 0.0),
        ("1,234", "en", 1234.0),
        ("12,5", "fr", 12.5),
        ("0.8k", "en", 800.0),
    ],
)
def test_parse_amount(text, lang, expected):
    assert parse_amount(text, lang) == pytest.approx(expected)


def test_no_amount():
    assert parse_amount(None) is None
    assert parse_amount("") is None
    assert parse_amount("no number here") is None


@pytest.mark.parametrize("lang", ["en", "es", "fr", "de"])
@pytest.mark.parametrize("style", [0, 1, 2])
@pytest.mark.parametrize("value", [0.5, 12.0, 9839.64, 138373.64, 3191058.32, 10_000_000.0])
def test_round_trip_with_the_generator(lang, style, value):
    """Every format the dispute generator writes parses back to the written value."""
    text = format_amount(value, lang, style)
    assert parse_amount(text, lang) == pytest.approx(written_value(value, lang, style), abs=0.01)
