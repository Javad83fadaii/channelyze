"""Manual category overrides for one channel (stage 7).

The automatic engine owns ``source_type=auto`` links.  The detail page lets
the user take over a channel without touching the matching logic:

* adding a category creates a ``manual`` link,
* removing an automatic link turns it into a ``manual`` + ``is_excluded``
  record so the next categorization run will not add it back,
* removing a manual link deletes the row,
* restoring an excluded link clears ``is_excluded``,
* choosing the main category puts that link first.

After every change the ranks of all non-excluded links are recomputed:

1. the manual link the user chose as main (rank 1),
2. the other manual links in their previous order,
3. the automatic links ordered by score (highest first, category id breaks
   ties, matching the engine order).

``is_shop`` is then recomputed for the channel.  A non-excluded commercial
link counts when it is manual (the user asserted it) or when its score
reaches ``strong_score`` (the same threshold the engine uses).
"""

from __future__ import annotations

from .models import CategorizationSettings, ChannelCategory


def _is_manual(link) -> bool:
    return link.source_type == ChannelCategory.SourceType.MANUAL


def _manual_sort_key(link):
    # rank 0 means "not ranked yet"; keep those after ranked manual links.
    return (link.rank if link.rank > 0 else 10_000, link.category_id)


def _auto_sort_key(link):
    # The engine sorts by score desc and category id asc.
    return (-link.score, link.category_id)


def recompute_channel_ranks(channel, primary_link=None) -> list:
    """Re-rank the non-excluded links of ``channel`` and return them in order.

    ``primary_link`` is the link the user just asked to be main.  When it is
    omitted, the current main manual link (rank 1) keeps that role; if there
    is no ranked manual link, the first manual link becomes main.
    """

    links = list(
        ChannelCategory.objects.filter(channel=channel, is_excluded=False)
    )
    manual = sorted((link for link in links if _is_manual(link)), key=_manual_sort_key)
    automatic = sorted(
        (link for link in links if not _is_manual(link)), key=_auto_sort_key
    )

    if primary_link is not None:
        primary = primary_link
    else:
        primary = next((link for link in manual if link.rank == 1), None)
        if primary is None and manual:
            primary = manual[0]

    primary_pk = primary.pk if primary is not None else None
    ordered = []
    if primary is not None:
        ordered.append(primary)
    ordered.extend(link for link in manual if link.pk != primary_pk)
    ordered.extend(automatic)

    changed = []
    for index, link in enumerate(ordered, 1):
        if link.rank != index:
            link.rank = index
            changed.append(link)
    if changed:
        ChannelCategory.objects.bulk_update(changed, ["rank"])
    return ordered


def recompute_channel_shop(channel) -> bool:
    """Recompute ``Channel.is_shop`` from the channel's non-excluded links."""

    settings = CategorizationSettings.current()
    strong_score = settings.strong_score or 0
    links = ChannelCategory.objects.filter(
        channel=channel, is_excluded=False, category__is_commercial=True
    ).select_related("category")
    is_shop = any(
        _is_manual(link) or link.score >= strong_score for link in links
    )
    if channel.is_shop != is_shop:
        channel.is_shop = is_shop
        channel.save(update_fields=["is_shop"])
    return is_shop


def apply_manual_change(channel, primary_link=None) -> None:
    """Recompute ranks and the shop flag after one manual edit."""

    recompute_channel_ranks(channel, primary_link=primary_link)
    recompute_channel_shop(channel)
