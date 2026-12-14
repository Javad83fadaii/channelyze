"""Which channel attributes actually contain data (for dynamic UI).

The list page hides filters, columns and search scopes that cannot match any
row.  The checks are cached for a short time because they run on every list
request; an import explicitly invalidates the cache.
"""

from __future__ import annotations

from django.conf import settings
from django.core.cache import cache

from .models import Channel, ChannelAdmin, Post

CACHE_KEY = "channels:data-availability:v1"
CACHE_SECONDS = 30


def channel_data_availability() -> dict:
    if getattr(settings, "TESTING", False):
        return _compute()
    data = cache.get(CACHE_KEY)
    if data is not None:
        return data
    data = _compute()
    cache.set(CACHE_KEY, data, CACHE_SECONDS)
    return data


def _compute() -> dict:
    return {
        "has_bio": Channel.objects.exclude(bio="").exists(),
        "has_members": Channel.objects.filter(members__isnull=False).exists(),
        "has_view_percent": Channel.objects.filter(view_percent__isnull=False).exists(),
        "has_view_rate": Channel.objects.filter(view_rate__isnull=False).exists(),
        "has_avg_views": Channel.objects.filter(avg_views_old__isnull=False).exists(),
        "has_status": Channel.objects.exclude(status="").exists(),
        "has_extracted_at": Channel.objects.filter(extracted_at__isnull=False).exists(),
        "has_result_type": Channel.objects.exclude(result_type="").exists(),
        "has_note": Channel.objects.exclude(note="").exists(),
        "has_posts": Post.objects.exists(),
        "has_admins": ChannelAdmin.objects.exists(),
        "has_categories": Channel.objects.filter(
            channel_categories__is_excluded=False
        ).exists(),
    }


def invalidate_availability() -> None:
    cache.delete(CACHE_KEY)
