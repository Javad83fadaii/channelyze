"""Automatic channel categorization engine.

Matching runs only on the normalized columns (``name_norm``, ``bio_norm`` and
``text_norm``). Keywords are pre-processed once and grouped by category, so the
hot loop does not touch the database per channel.

Match modes
-----------
* ``exact`` matches a complete token (or a complete multi-word phrase).
* ``prefix`` matches at a token boundary and lets the last token continue, so
  ``فروشگاه`` matches ``فروشگاهی`` but ``رمان`` does not match ``آرمان``.
* ``contains`` is a raw substring match and is no longer the default.

Double-count prevention
-----------------------
Inside one category and one text source (name, bio or a single post), matches
that overlap are reduced to the longest one. This stops pairs such as
``آموزش``/``آموزشگاه`` or ``کالا``/``کالای`` from adding the same evidence
twice. Different sources are scored independently.

Scoring model
-------------
Each keyword stores one score per source. For every unique keyword that
matches a channel::

    contribution = (score_name if name_hit else 0)
                 + (score_bio if bio_hit else 0)
                 + min(post_hits, post_limit) × score_posts

``post_hits`` counts distinct posts (latest and older copies of the same post
are de-duplicated by ``post_id``). Penalty keywords have ``score_posts = 0``,
so they never punish a channel just for mentioning the phrase in a post. The
total posts contribution of a category is capped by ``posts_cap``.

After scoring, the filters are applied in this order:

1. ``posts_cap``: cap the total posts score of the category.
2. ``min_score``: the category score must reach the threshold.
3. ``posts_only_min_score``: a category with no positive name/bio score must
   reach this higher threshold (0 disables the rule).
4. ``relative_cutoff``: the score must be at least this percentage of the
   best category score for the same channel (0 disables the filter).
5. ``max_categories``: only the top N categories remain (0 means unlimited).

The surviving categories get ``rank`` 1..N, where 1 is the main category, and
``level`` is ``strong`` when the score reaches ``strong_score``. A channel is
marked ``is_shop`` when one of its non-excluded links points to a commercial
category with a score of at least ``SHOP_MIN_SCORE``.
"""

from __future__ import annotations

import random
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable

from django.db import transaction
from django.db.models import Count

from channels.models import Channel, Post

from .models import CategorizationSettings, ChannelCategory, Keyword
from .versions import current_version, mark_categorized

BATCH_SIZE = 1000
SHOP_MIN_SCORE = 6
ProgressCallback = Callable[["CategorizationReport", int, int], None]

_SOURCE_ORDER = (
    (ChannelCategory.Source.NAME, "name"),
    (ChannelCategory.Source.BIO, "bio"),
    (ChannelCategory.Source.POSTS, "posts"),
)


class CategorizationBusyError(Exception):
    """Another categorization run is already active."""


@dataclass
class CategorizationReport:
    only_uncategorized: bool = False
    total_channels: int = 0
    categorized: int = 0
    links_created: int = 0
    skipped_excluded: int = 0
    strong_links: int = 0
    probable_links: int = 0
    shops: int = 0
    per_category: dict = field(default_factory=dict)
    elapsed: float = 0.0

    def to_dict(self) -> dict:
        return {
            "only_uncategorized": self.only_uncategorized,
            "total_channels": self.total_channels,
            "categorized": self.categorized,
            "links_created": self.links_created,
            "skipped_excluded": self.skipped_excluded,
            "strong_links": self.strong_links,
            "probable_links": self.probable_links,
            "shops": self.shops,
            "per_category": self.per_category,
            "elapsed": round(self.elapsed, 3),
        }


@dataclass
class PreviewReport:
    """In-memory categorization preview. Nothing is written to the database."""

    sample_size: int = 0
    total_channels: int = 0
    categorized: int = 0
    uncategorized: int = 0
    uncategorized_percent: float = 0.0
    shops: int = 0
    strong_links: int = 0
    probable_links: int = 0
    histogram: list = field(default_factory=list)
    per_category: list = field(default_factory=list)
    random_channels: list = field(default_factory=list)
    top_channels: list = field(default_factory=list)
    elapsed: float = 0.0
    settings: dict = field(default_factory=dict)
    only_uncategorized: bool = False

    def to_dict(self) -> dict:
        return {
            "sample_size": self.sample_size,
            "total_channels": self.total_channels,
            "categorized": self.categorized,
            "uncategorized": self.uncategorized,
            "uncategorized_percent": self.uncategorized_percent,
            "histogram": self.histogram,
            "per_category": self.per_category,
            "random_channels": self.random_channels,
            "top_channels": self.top_channels,
            "elapsed": round(self.elapsed, 3),
            "settings": self.settings,
            "only_uncategorized": self.only_uncategorized,
        }


@dataclass
class _Compiled:
    """Pre-processed keywords for one category."""

    category_id: int
    name: str
    is_commercial: bool
    keywords: list
    # (norm, phrase, score_name, score_bio, score_posts, mode, keyword_id)


def _compile(settings=None) -> tuple[list[_Compiled], CategorizationSettings]:
    settings = settings or CategorizationSettings.load()
    grouped: dict[int, list] = defaultdict(list)
    meta: dict[int, tuple[str, bool]] = {}
    rows = (
        Keyword.objects.filter(is_active=True, category__is_active=True)
        .values_list(
            "category_id",
            "category__name",
            "category__is_commercial",
            "phrase",
            "phrase_norm",
            "score_name",
            "score_bio",
            "score_posts",
            "match_mode",
            "id",
        )
        .order_by("category_id", "id")
    )
    for (
        category_id,
        category_name,
        is_commercial,
        phrase,
        phrase_norm,
        score_name,
        score_bio,
        score_posts,
        mode,
        keyword_id,
    ) in rows:
        meta[category_id] = (category_name, bool(is_commercial))
        grouped[category_id].append(
            (
                phrase_norm,
                phrase,
                score_name,
                score_bio,
                score_posts,
                mode,
                keyword_id,
            )
        )
    compiled = [
        _Compiled(
            category_id=category_id,
            name=meta[category_id][0],
            is_commercial=meta[category_id][1],
            keywords=items,
        )
        for category_id, items in grouped.items()
    ]
    return compiled, settings


def _find_spans(text: str, norm: str, mode: str) -> list[tuple[int, int]]:
    """Return every occurrence span of ``norm`` in ``text`` for ``mode``."""
    if not text or not norm:
        return []
    spans: list[tuple[int, int]] = []
    if mode == Keyword.MatchMode.EXACT:
        padded = f" {text} "
        needle = f" {norm} "
        start = 0
        while True:
            index = padded.find(needle, start)
            if index < 0:
                break
            begin = index - 1
            spans.append((begin, begin + len(norm)))
            start = index + 1
        return spans
    if mode == Keyword.MatchMode.PREFIX:
        start = 0
        while True:
            index = text.find(norm, start)
            if index < 0:
                break
            if index == 0 or text[index - 1] == " ":
                spans.append((index, index + len(norm)))
            start = index + 1
        return spans
    start = 0
    while True:
        index = text.find(norm, start)
        if index < 0:
            break
        spans.append((index, index + len(norm)))
        start = index + 1
    return spans


def _selected_keywords(text: str, keywords) -> set[int]:
    """Pick the longest non-overlapping keyword match in one text source."""
    occurrences: list[tuple[int, int, int, int]] = []
    for index, keyword in enumerate(keywords):
        norm, mode = keyword[0], keyword[5]
        for start, end in _find_spans(text, norm, mode):
            occurrences.append((end - start, start, end, index))
    if not occurrences:
        return set()
    occurrences.sort(key=lambda item: (-item[0], item[1], item[3]))
    occupied: list[tuple[int, int]] = []
    selected: set[int] = set()
    for _length, start, end, index in occurrences:
        if any(start < other_end and end > other_start for other_start, other_end in occupied):
            continue
        selected.add(index)
        occupied.append((start, end))
    return selected


def categorize_channels(
    *,
    only_uncategorized: bool = False,
    progress: ProgressCallback | None = None,
) -> CategorizationReport:
    """Recompute automatic category links for all (or uncategorized) channels."""
    started = time.perf_counter()
    report = CategorizationReport(only_uncategorized=only_uncategorized)
    version_at_start = current_version()
    compiled, settings = _compile()
    queryset = Channel.objects.all()
    if only_uncategorized:
        categorized_ids = ChannelCategory.objects.filter(
            is_excluded=False
        ).values("channel_id")
        queryset = queryset.exclude(pk__in=categorized_ids)
    total = queryset.count()
    report.total_channels = total
    _safe_progress(progress, report, 0, total)

    # A full run recomputes every keyword's match count. An incremental
    # ``--only-uncategorized`` run leaves the existing counters untouched,
    # because channels that were not rescored have no new evidence.
    match_counts = None if only_uncategorized else defaultdict(set)

    processed = 0
    for chunk in _chunks(queryset, BATCH_SIZE):
        channels = list(chunk)
        if not channels:
            continue
        _process_chunk(channels, compiled, settings, report, match_counts)
        processed += len(channels)
        _safe_progress(progress, report, processed, total)

    if match_counts is not None:
        _update_match_counts(match_counts)
    _refresh_levels(settings)
    refresh_is_shop()
    if not only_uncategorized:
        # Only a full run covers every channel, so it is the only run that can
        # clear the «keywords changed after categorization» warning.
        mark_categorized(version_at_start)
    report.strong_links = ChannelCategory.objects.filter(
        is_excluded=False, level=ChannelCategory.Level.STRONG
    ).count()
    report.probable_links = ChannelCategory.objects.filter(
        is_excluded=False, level=ChannelCategory.Level.PROBABLE
    ).count()
    report.shops = Channel.objects.filter(is_shop=True).count()
    report.elapsed = time.perf_counter() - started
    _safe_progress(progress, report, total, total)
    return report


def _update_match_counts(match_counts) -> None:
    """Persist distinct-channel counts for every keyword."""
    keywords = list(Keyword.objects.all())
    for keyword in keywords:
        keyword.match_count = len(match_counts.get(keyword.pk, ()))
    if keywords:
        Keyword.objects.bulk_update(keywords, ["match_count"], batch_size=500)


def _chunks(queryset, size: int):
    """Yield primary-key slices so the ORM never materialises everything."""
    last_pk = 0
    while True:
        batch = list(
            queryset.filter(pk__gt=last_pk)
            .order_by("pk")
            .only("pk", "name_norm", "bio_norm")[:size]
        )
        if not batch:
            return
        yield batch
        last_pk = batch[-1].pk


def _load_posts(channel_ids):
    posts = defaultdict(list)
    for channel_id, post_id, text_norm in (
        Post.objects.filter(channel_id__in=channel_ids)
        .order_by("channel_id", "id")
        .values_list("channel_id", "post_id", "text_norm")
    ):
        posts[channel_id].append((post_id, text_norm))
    return posts


def _load_excluded(channel_ids):
    excluded = defaultdict(set)
    for channel_id, category_id in ChannelCategory.objects.filter(
        channel_id__in=channel_ids, is_excluded=True
    ).values_list("channel_id", "category_id"):
        excluded[channel_id].add(category_id)
    return excluded


def _refresh_levels(settings) -> None:
    """Keep manual and auto links at the level implied by the saved scores."""
    ChannelCategory.objects.filter(score__gte=settings.strong_score).update(
        level=ChannelCategory.Level.STRONG
    )
    ChannelCategory.objects.filter(score__lt=settings.strong_score).update(
        level=ChannelCategory.Level.PROBABLE
    )


def refresh_is_shop(channel_ids=None) -> None:
    """Recompute ``Channel.is_shop`` from non-excluded commercial links.

    Passing ``channel_ids`` limits the work to those channels, which is what
    the manual exclusion views need. Without it every channel is refreshed,
    which is what a full categorization run does.
    """
    links = ChannelCategory.objects.filter(
        is_excluded=False,
        category__is_commercial=True,
        score__gte=SHOP_MIN_SCORE,
    )
    if channel_ids is None:
        shop_ids = links.values("channel_id")
        Channel.objects.filter(pk__in=shop_ids).update(is_shop=True)
        Channel.objects.exclude(pk__in=shop_ids).update(is_shop=False)
        return
    ids = list(channel_ids)
    if not ids:
        return
    shop_ids = links.filter(channel_id__in=ids).values("channel_id")
    Channel.objects.filter(pk__in=ids).update(is_shop=False)
    Channel.objects.filter(pk__in=shop_ids).update(is_shop=True)


def _load_manual_shop_links(channel_ids):
    result = defaultdict(set)
    for channel_id, category_id in ChannelCategory.objects.filter(
        channel_id__in=channel_ids,
        source_type=ChannelCategory.SourceType.MANUAL,
        is_excluded=False,
        category__is_commercial=True,
        score__gte=SHOP_MIN_SCORE,
    ).values_list("channel_id", "category_id"):
        result[channel_id].add(category_id)
    return result


def _process_chunk(channels, compiled, settings, report, match_counts=None) -> None:
    channel_ids = [channel.pk for channel in channels]
    posts = _load_posts(channel_ids)
    excluded = _load_excluded(channel_ids)

    links = []
    linked_channels: set[int] = set()
    for channel in channels:
        unique_posts = _unique_posts(posts.get(channel.pk, []))
        candidates, skipped = _ranked_candidates(
            channel,
            unique_posts,
            compiled,
            settings,
            excluded.get(channel.pk, set()),
            match_counts=match_counts,
        )
        report.skipped_excluded += skipped
        for candidate in candidates:
            links.append(
                ChannelCategory(
                    channel_id=channel.pk,
                    category_id=candidate["category_id"],
                    score=round(candidate["score"], 4),
                    source=candidate["source"],
                    source_type=ChannelCategory.SourceType.AUTO,
                    matched_keywords=candidate["matched_keywords"],
                    rank=candidate["rank"],
                    level=candidate["level"],
                )
            )
        if candidates:
            linked_channels.add(channel.pk)

    with transaction.atomic():
        ChannelCategory.objects.filter(
            channel_id__in=channel_ids,
            source_type=ChannelCategory.SourceType.AUTO,
        ).delete()
        if links:
            ChannelCategory.objects.bulk_create(
                links, batch_size=BATCH_SIZE, ignore_conflicts=True
            )
    report.links_created += len(links)
    report.categorized += len(linked_channels)
    for link in links:
        report.per_category[link.category_id] = (
            report.per_category.get(link.category_id, 0) + 1
        )


def _unique_posts(pairs) -> list[str]:
    seen: set[str] = set()
    texts: list[str] = []
    for post_id, text_norm in pairs:
        if post_id in seen:
            continue
        seen.add(post_id)
        if text_norm:
            texts.append(text_norm)
    return texts


def _score_channel(channel, post_texts, compiled, settings, match_counts=None):
    name = channel.name_norm or ""
    bio = channel.bio_norm or ""
    scores: dict[int, float] = {}
    sources: dict[int, dict[str, float]] = {}
    matched: dict[int, list[str]] = {}

    for category in compiled:
        keywords = category.keywords
        name_selected = _selected_keywords(name, keywords)
        bio_selected = _selected_keywords(bio, keywords)
        post_hits = [0] * len(keywords)
        post_selected: set[int] = set()
        if settings.post_limit > 0:
            for text in post_texts:
                selected = _selected_keywords(text, keywords)
                post_selected |= selected
                for index in selected:
                    post_hits[index] += 1

        if match_counts is not None:
            # Count every channel where the keyword matched selected text,
            # independent of whether the category survives later filters.
            for index in name_selected | bio_selected | post_selected:
                match_counts[keywords[index][6]].add(channel.pk)

        name_sum = sum(keywords[index][2] for index in name_selected)
        bio_sum = sum(keywords[index][3] for index in bio_selected)
        posts_sum = 0.0
        phrases: list[str] = []

        for index, keyword in enumerate(keywords):
            phrase = keyword[1]
            score_name = keyword[2]
            score_bio = keyword[3]
            score_posts = keyword[4]
            contribution = 0.0
            if index in name_selected:
                contribution += score_name
            if index in bio_selected:
                contribution += score_bio
            hits = (
                min(post_hits[index], settings.post_limit)
                if settings.post_limit > 0
                else 0
            )
            if hits and score_posts:
                contribution += hits * score_posts
                posts_sum += hits * score_posts
            if contribution:
                phrases.append(phrase)

        if settings.posts_cap > 0 and posts_sum > settings.posts_cap:
            posts_sum = settings.posts_cap
        score = name_sum + bio_sum + posts_sum
        if phrases:
            scores[category.category_id] = score
            sources[category.category_id] = {
                "name": name_sum,
                "bio": bio_sum,
                "posts": posts_sum,
            }
            matched[category.category_id] = phrases

    return scores, sources, matched


def _best_source(source_sums: dict[str, float]) -> str:
    return max(
        source_sums,
        key=lambda key: (source_sums[key], -_source_rank(key)),
    )


def _ranked_candidates(
    channel,
    post_texts,
    compiled,
    settings,
    excluded_ids=frozenset(),
    match_counts=None,
):
    """Score one channel and return the surviving category candidates."""
    scores, sources, matched = _score_channel(
        channel, post_texts, compiled, settings, match_counts=match_counts
    )
    candidates = []
    skipped_excluded = 0
    for category_id, score in scores.items():
        if score <= 0 or score < settings.min_score:
            continue
        if category_id in excluded_ids:
            skipped_excluded += 1
            continue
        source_sums = sources[category_id]
        if not (source_sums["name"] > 0 or source_sums["bio"] > 0):
            if score < settings.posts_only_min_score:
                continue
        candidates.append(
            {
                "category_id": category_id,
                "score": score,
                "source": _best_source(source_sums),
                "matched_keywords": matched[category_id],
                "rank": 0,
                "level": (
                    ChannelCategory.Level.STRONG
                    if score >= settings.strong_score
                    else ChannelCategory.Level.PROBABLE
                ),
            }
        )

    if not candidates:
        return [], skipped_excluded

    if settings.relative_cutoff > 0:
        best = max(candidate["score"] for candidate in candidates)
        threshold = best * (settings.relative_cutoff / 100.0)
        candidates = [
            candidate for candidate in candidates if candidate["score"] >= threshold
        ]

    candidates.sort(key=lambda candidate: (-candidate["score"], candidate["category_id"]))
    if settings.max_categories > 0:
        candidates = candidates[: settings.max_categories]
    for rank, candidate in enumerate(candidates, 1):
        candidate["rank"] = rank
    return candidates, skipped_excluded


def _source_rank(source: str) -> int:
    for index, (code, _) in enumerate(_SOURCE_ORDER):
        if code == source:
            return index
    return len(_SOURCE_ORDER)


def _safe_progress(progress, report, processed: int, total: int) -> None:
    if progress is None:
        return
    try:
        progress(report, processed, total)
    except Exception:  # a broken UI callback must not stop the engine
        pass


def preview_categorization(
    *,
    sample_size: int = 1000,
    only_uncategorized: bool = False,
    settings: CategorizationSettings | None = None,
    seed: int | None = None,
) -> PreviewReport:
    """Categorize a random sample in memory without writing anything."""
    started = time.perf_counter()
    settings = settings or CategorizationSettings.current()
    compiled, _ = _compile(settings=settings)
    queryset = Channel.objects.all()
    if only_uncategorized:
        categorized_ids = ChannelCategory.objects.filter(
            is_excluded=False
        ).values("channel_id")
        queryset = queryset.exclude(pk__in=categorized_ids)

    total = queryset.count()
    pks = list(queryset.order_by("pk").values_list("pk", flat=True))
    rng = random.Random(seed)
    if sample_size and sample_size > 0 and sample_size < len(pks):
        pks = rng.sample(pks, sample_size)

    by_pk = Channel.objects.filter(pk__in=pks).only(
        "pk", "channel_id", "name", "name_norm", "bio_norm"
    ).in_bulk()
    channels = [by_pk[pk] for pk in pks if pk in by_pk]
    channel_ids = [channel.pk for channel in channels]
    posts = _load_posts(channel_ids)
    excluded = _load_excluded(channel_ids)
    manual_shop = _load_manual_shop_links(channel_ids)
    category_names = {category.category_id: category.name for category in compiled}
    category_commercial = {
        category.category_id: category.is_commercial for category in compiled
    }

    histogram = Counter()
    per_category = Counter()
    records = []
    strong_links = 0
    probable_links = 0
    for channel in channels:
        unique_posts = _unique_posts(posts.get(channel.pk, []))
        candidates, _ = _ranked_candidates(
            channel,
            unique_posts,
            compiled,
            settings,
            excluded.get(channel.pk, set()),
        )
        categories = [
            {
                "category_id": candidate["category_id"],
                "name": category_names.get(candidate["category_id"], ""),
                "score": round(candidate["score"], 4),
                "source": candidate["source"],
                "matched_keywords": candidate["matched_keywords"],
                "rank": candidate["rank"],
                "level": candidate["level"],
            }
            for candidate in candidates
        ]
        strong_links += sum(
            1
            for category in categories
            if category["level"] == ChannelCategory.Level.STRONG
        )
        probable_links += sum(
            1
            for category in categories
            if category["level"] == ChannelCategory.Level.PROBABLE
        )
        is_shop = bool(manual_shop.get(channel.pk)) or any(
            category_commercial.get(candidate["category_id"])
            and candidate["score"] >= SHOP_MIN_SCORE
            for candidate in candidates
        )
        count = len(categories)
        histogram["4+" if count >= 4 else str(count)] += 1
        for category in categories:
            per_category[category["name"]] += 1
        records.append(
            {
                "channel_id": channel.channel_id,
                "name": channel.name or channel.channel_id,
                "is_shop": is_shop,
                "categories": categories,
                "_score_sum": sum(
                    category["score"] for category in categories
                ),
            }
        )

    top_channels = sorted(
        records,
        key=lambda record: (
            -len(record["categories"]),
            -record["_score_sum"],
            record["channel_id"],
        ),
    )[:10]
    for record in records:
        record.pop("_score_sum", None)
    random_channels = (
        rng.sample(records, min(20, len(records))) if records else []
    )

    sample_count = len(records)
    uncategorized = histogram.get("0", 0)
    return PreviewReport(
        sample_size=sample_count,
        total_channels=total,
        categorized=sample_count - uncategorized,
        uncategorized=uncategorized,
        uncategorized_percent=(
            round(uncategorized * 100 / sample_count, 1) if sample_count else 0.0
        ),
        shops=sum(1 for record in records if record["is_shop"]),
        strong_links=strong_links,
        probable_links=probable_links,
        histogram=[
            {"label": label, "count": histogram.get(label, 0)}
            for label in ("0", "1", "2", "3", "4+")
        ],
        per_category=[
            {"name": name, "count": count}
            for name, count in sorted(
                per_category.items(), key=lambda item: (-item[1], item[0])
            )
        ],
        random_channels=random_channels,
        top_channels=top_channels,
        elapsed=time.perf_counter() - started,
        settings={
            "min_score": settings.min_score,
            "posts_cap": settings.posts_cap,
            "posts_only_min_score": settings.posts_only_min_score,
            "strong_score": settings.strong_score,
            "relative_cutoff": settings.relative_cutoff,
            "max_categories": settings.max_categories,
            "post_limit": settings.post_limit,
        },
        only_uncategorized=only_uncategorized,
    )


def uncategorized_channels():
    """Channels without any non-excluded category link."""
    linked = ChannelCategory.objects.filter(is_excluded=False).values("channel_id")
    return Channel.objects.exclude(pk__in=linked)


def category_counts() -> dict[int, int]:
    """Non-excluded link count per category (for the management page)."""
    result: dict[int, int] = {}
    for row in (
        ChannelCategory.objects.filter(is_excluded=False)
        .values("category_id")
        .annotate(total=Count("id"))
    ):
        result[row["category_id"]] = row["total"]
    return result
