"""Turn an amount copied verbatim from a message into a number, deterministically.

The LLM is good at finding the amount in the text and bad at arithmetic on it: in prompt v2 it read the Spanish
"138.373,64" as 13837.64 and dropped the "k" of "10000.0k". So the LLM only copies the span (`amount_text`) and
this function, which is unit-tested, does the conversion.
"""

import re

MULTIPLIERS = {
    "k": 1_000,
    "mil": 1_000,
    "mille": 1_000,
    "tausend": 1_000,
    "m": 1_000_000,
    "mio": 1_000_000,
    "million": 1_000_000,
    "millones": 1_000_000,
    "millions": 1_000_000,
    "millionen": 1_000_000,
}
NUMBER = re.compile(r"\d[\d.,\s]*\d|\d")
WORD = re.compile(r"[a-zà-ÿ]+")


def _to_float(digits: str, language: str | None) -> float:
    s = re.sub(r"\s", "", digits)
    has_dot, has_comma = "." in s, "," in s
    if has_dot and has_comma:  # the last separator is the decimal one
        decimal = "," if s.rfind(",") > s.rfind(".") else "."
        thousands = "." if decimal == "," else ","
        return float(s.replace(thousands, "").replace(decimal, "."))
    sep = "," if has_comma else "." if has_dot else None
    if sep is None:
        return float(s)
    parts = s.split(sep)
    if len(parts) > 2:  # 1.234.567 or 1,234,567
        return float(s.replace(sep, ""))
    head, tail = parts
    if len(tail) == 3 and (sep == "," or language in ("es", "de", "fr")) and head != "0":
        return float(head + tail)  # 1,234 (en) or 1.234 (es/de/fr): a thousands separator
    return float(head + "." + tail)


def parse_amount(text: str | None, language: str | None = None) -> float | None:
    """'9.839,64' -> 9839.64, '$9,839.64' -> 9839.64, 'about 9.8k' -> 9800, 'unos 10 mil' -> 10000."""
    if not text:
        return None
    lowered = text.lower()
    match = NUMBER.search(lowered)
    if not match:
        return None
    value = _to_float(match.group(), (language or "").lower() or None)
    after = lowered[match.end() :].strip()
    word = WORD.match(after)
    if word and word.group() in MULTIPLIERS:
        value *= MULTIPLIERS[word.group()]
    return round(value, 2)
