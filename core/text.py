"""Persian text normalization shared by every app.

Rules
-----
* Arabic letter variants are mapped to Persian letters (ي→ی, ك→ک, ...).
* Tatweel, diacritics and invisible control characters are removed.
* ZWNJ (نیم‌فاصله) becomes a normal space. Reason: it keeps word boundaries
  for search, so "می‌خواهم" and "می خواهم" produce the same two tokens and
  keyword phrases match both spellings. Deleting the ZWNJ would join the
  words and break phrase matching.
* Persian/Arabic digits become ASCII digits, Latin letters become lowercase.
* Emoji, punctuation and symbols become spaces; letters, digits and "_" stay.
* An underscore that touches a Persian letter becomes a space
  ("#تشک_مهمان" → "تشک مهمان"), while underscores inside Latin/numeric
  tokens (channel ids such as "modares_abdollahi") are kept.
* Whitespace is collapsed and the result is stripped.

The functions are pure and never raise for None/empty input.

Performance note
----------------
``str.translate`` visits every character, which made bulk normalization of
~32 million characters noticeably slow. Most characters need no change, so we
first replace only the "special" characters (with a compiled regex that fails
fast on everything else) and then let one regex collapse every non-word run.
"""

import re

# --- Character mapping ------------------------------------------------------

# Arabic letter variants → Persian letters.
_LETTERS = {
    "\u064a": "\u06cc",  # ي → ی
    "\u0643": "\u06a9",  # ك → ک
    "\u0629": "\u0647",  # ة → ه
    "\u06c0": "\u0647",  # ۀ → ه
    "\u0623": "\u0627",  # أ → ا
    "\u0625": "\u0627",  # إ → ا
    "\u0671": "\u0627",  # ٱ → ا
    "\u0624": "\u0648",  # ؤ → و
    "\u0626": "\u06cc",  # ئ → ی
    "\u0622": "\u0627",  # آ → ا
}

# Persian and Arabic-Indic digits → ASCII digits.
_DIGITS = {
    char: str(offset)
    for digits in ("۰۱۲۳۴۵۶۷۸۹", "٠١٢٣٤٥٦٧٨٩")
    for offset, char in enumerate(digits)
}

# Characters that act as a word separator.
_SPACES = (
    "\u200c"  # ZWNJ (نیم‌فاصله)
    "\u200b"  # zero-width space
    "\u00a0"  # no-break space
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u202f"  # narrow no-break space
    "\u205f"  # medium mathematical space
    "\u3000"  # ideographic space
)

# Characters that must disappear without leaving a separator.
_DELETED = (
    "\u0640"  # tatweel / کشیده
    "\u00ad"  # soft hyphen
    "\u200d"  # ZWJ
    "\u200e\u200f"  # LRM / RLM
    "\u202a\u202b\u202c\u202d\u202e"  # bidi embeddings/overrides
    "\u2060\u2061\u2062\u2063\u2064"  # word joiner and invisible operators
    "\u2066\u2067\u2068\u2069"  # bidi isolates
    "\ufeff"  # BOM / zero-width no-break space
)

# Arabic diacritics (اعراب), Quranic marks and the superscript alef.
_DELETED_RANGES = (
    (0x0610, 0x061A),
    (0x064B, 0x065F),
    (0x0670, 0x0670),
    (0x06D6, 0x06ED),
)

_REPLACEMENTS: dict[str, str] = {}
_REPLACEMENTS.update(_LETTERS)
_REPLACEMENTS.update(_DIGITS)
_REPLACEMENTS.update({char: " " for char in _SPACES})
_REPLACEMENTS.update({char: "" for char in _DELETED})
for _start, _end in _DELETED_RANGES:
    for _codepoint in range(_start, _end + 1):
        _REPLACEMENTS[chr(_codepoint)] = ""


def _build_special_pattern() -> re.Pattern[str]:
    literals = "".join(_LETTERS) + "".join(_DIGITS) + _SPACES + _DELETED
    parts = [re.escape(char) for char in literals]
    # Diacritics are contiguous ranges, so express them as ranges instead.
    parts += [f"\\u{start:04x}-\\u{end:04x}" for start, end in _DELETED_RANGES]
    return re.compile("[" + "".join(parts) + "]")


_SPECIAL_RE = _build_special_pattern()

# Persian/Arabic letters around an underscore make it a word separator.
_PERSIAN_LETTERS = "\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff"
_FA_UNDERSCORE_RE = re.compile(
    rf"(?<=[{_PERSIAN_LETTERS}])_+|_+(?=[{_PERSIAN_LETTERS}])"
)

# Everything that is not a letter, digit or underscore becomes one space.
_NON_WORD_RE = re.compile(r"[^\w]+", re.UNICODE)


def _replace_special(match: re.Match[str]) -> str:
    return _REPLACEMENTS[match.group()]


def normalize_fa(text: str | None) -> str:
    """Return a normalized, lowercase, token-friendly Persian string."""
    if not text:
        return ""
    if not isinstance(text, str):
        text = str(text)

    if _SPECIAL_RE.search(text):
        text = _SPECIAL_RE.sub(_replace_special, text)
    if "_" in text and _FA_UNDERSCORE_RE.search(text):
        text = _FA_UNDERSCORE_RE.sub(" ", text)
    text = text.lower()
    # This already collapses runs of spaces, so only a strip is left.
    return _NON_WORD_RE.sub(" ", text).strip()


def tokenize(text: str | None) -> list[str]:
    """Normalize the text and return its tokens."""
    normalized = normalize_fa(text)
    return normalized.split() if normalized else []
