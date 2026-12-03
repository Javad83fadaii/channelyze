"""Keyword workspace version tracking (stage 6b).

``keywords_version`` grows whenever the keyword set or one of its editable
fields changes. A complete categorization run records the version it covered
in ``categorized_version``. When the two differ, the UI offers a recategorize
button.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager

from django.db.models import F

from .models import CategorizationSettings

_state = threading.local()


def _suspended() -> bool:
    return bool(getattr(_state, "suspended", False))


@contextmanager
def suspend_version_bumps():
    """Suppress per-row bumps during a bulk delete, then bump once."""

    previous = getattr(_state, "suspended", False)
    _state.suspended = True
    try:
        yield
    finally:
        _state.suspended = previous


def _row():
    obj, _ = CategorizationSettings.objects.get_or_create(pk=1)
    return obj


def current_version() -> int:
    value = (
        CategorizationSettings.objects.filter(pk=1)
        .values_list("keywords_version", flat=True)
        .first()
    )
    return int(value or 0)


def bump_keywords_version(amount: int = 1) -> int:
    """Atomically increase the keyword version if the settings row exists.

    The row is created by the first full categorization (or by opening the
    workspace). Before that there is nothing to invalidate: no categorization
    has covered the keyword set yet. Creating the row here would make a plain
    preview/import have the surprising side effect of writing settings.
    """

    if _suspended():
        return current_version()
    CategorizationSettings.objects.filter(pk=1).update(
        keywords_version=F("keywords_version") + amount
    )
    return current_version()


def mark_categorized(version: int | None = None) -> int:
    """Store the keyword version covered by a successful full categorization."""

    _row()
    if version is None:
        version = current_version()
    CategorizationSettings.objects.filter(pk=1).update(
        categorized_version=max(0, int(version))
    )
    return int(version)


def version_state() -> dict:
    obj, _ = CategorizationSettings.objects.get_or_create(pk=1)
    return {
        "keywords_version": obj.keywords_version,
        "categorized_version": obj.categorized_version,
        "dirty": obj.keywords_version != obj.categorized_version,
        "frequent_threshold": obj.frequent_threshold,
    }


def needs_recategorization() -> bool:
    row = (
        CategorizationSettings.objects.filter(pk=1)
        .values("keywords_version", "categorized_version")
        .first()
    )
    if not row:
        return False
    return row["keywords_version"] != row["categorized_version"]
