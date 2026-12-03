"""Signals that bump the keyword version on single-row changes.

Bulk operations bypass Django signals, so the views and the importer call
``bump_keywords_version`` explicitly. ``post_save`` ignores match_count-only
updates, because categorization updates that counter without changing a
keyword definition.
"""

from __future__ import annotations

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import Keyword
from .versions import bump_keywords_version


@receiver(post_save, sender=Keyword)
def keyword_saved(sender, instance, created, raw=False, update_fields=None, **kwargs):
    if raw:
        return
    if not created and update_fields is not None:
        fields = set(update_fields)
        # Keyword.save() always adds phrase_norm; a match-count refresh is not
        # a definition change and must not make the categorization stale.
        if fields - {"phrase_norm"} <= {"match_count"}:
            return
    bump_keywords_version()


@receiver(post_delete, sender=Keyword)
def keyword_deleted(sender, instance, raw=False, **kwargs):
    if raw:
        return
    bump_keywords_version()
