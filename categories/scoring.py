"""Shared keyword strength presets.

The workbook defines three source scores for each keyword:

* strong:  name 6, bio 4, posts 2
* weak:    name 3, bio 2, posts 1
* penalty: name -6, bio -4, posts 0

The values live here so the importer, the forms and the bulk-add view all use
the same numbers.
"""

from __future__ import annotations

STRENGTH_SCORES = {
    "strong": (6.0, 4.0, 2.0),
    "weak": (3.0, 2.0, 1.0),
    "penalty": (-6.0, -4.0, 0.0),
}

STRENGTH_LABELS = {
    "strong": "قوی (۶/۴/۲)",
    "weak": "ضعیف (۳/۲/۱)",
    "penalty": "جریمه (-۶/-۴/۰)",
}

TYPE_STRENGTH = {
    "قوی": "strong",
    "ضعیف": "weak",
    "ضد (جریمه)": "penalty",
}

TYPE_SCORES = {
    type_name: STRENGTH_SCORES[strength]
    for type_name, strength in TYPE_STRENGTH.items()
}

STRENGTH_ALIASES = {
    "strong": "strong",
    "weak": "weak",
    "penalty": "penalty",
    "قوی": "strong",
    "ضعیف": "weak",
    "جریمه": "penalty",
}

TYPE_LABELS = {
    "strong": "قوی",
    "weak": "ضعیف",
    "penalty": "جریمه",
    "custom": "سفارشی",
}


def scores_for_strength(strength: str) -> tuple[float, float, float]:
    """Return ``(name, bio, posts)`` scores for a strength key."""
    return STRENGTH_SCORES.get(strength, STRENGTH_SCORES["strong"])


def keyword_type(
    score_name: float | None,
    score_bio: float | None,
    score_posts: float | None,
) -> str:
    """Exact preset detection for the workspace; anything else is custom."""

    values = (
        float(score_name or 0),
        float(score_bio or 0),
        float(score_posts or 0),
    )
    for strength, preset in STRENGTH_SCORES.items():
        if all(abs(value - expected) < 1e-9 for value, expected in zip(values, preset)):
            return strength
    return "custom"


def keyword_type_label(
    score_name: float | None,
    score_bio: float | None,
    score_posts: float | None,
) -> str:
    return TYPE_LABELS[keyword_type(score_name, score_bio, score_posts)]


def strength_for_scores(
    score_name: float | None,
    score_bio: float | None,
    score_posts: float | None,
) -> str:
    """Best-effort inverse of :func:`scores_for_strength` for edit forms."""
    name = float(score_name or 0)
    bio = float(score_bio or 0)
    if name < 0 or bio < 0:
        return "penalty"
    if name >= 6 or bio >= 4:
        return "strong"
    if name >= 3 or bio >= 2:
        return "weak"
    return "strong"
