"""Extract admin handles from raw channel bios (and optionally posts).

The extractor works on the raw ``Channel.bio`` text, never on the normalized
copy, because normalization removes punctuation such as ``@`` and ``/`` that
carries the handle. All regular expressions are compiled once at import time
and database writes are batched, so a 90k-row file stays fast.

Public API
----------
``normalize_handle(value)``
    Normalize/validate one handle (lowercase, no ``@``, 4–32 characters).
``extract_handles(text, channel_id, source)``
    Return the candidates found in one piece of text.
``extract_admins(scan_posts=False, progress=None)``
    Scan every channel and upsert ``AdminHandle``/``ChannelAdmin`` rows.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Iterable

from django.db import transaction
from django.db.models import Q

from .models import AdminBlocklist, AdminHandle, Channel, ChannelAdmin, Post

# --- Compiled patterns ------------------------------------------------------

# A bare @handle. The negative look-behind is what rejects e-mail addresses
# (``name@example.com``), because the @ follows a letter there.
HANDLE_RE = re.compile(
    r"(?<![A-Za-z0-9_@])@([A-Za-z][A-Za-z0-9_]{3,31})(?![A-Za-z0-9_])"
)

# Telegram/Eitaa/Bale/Rubika/Instagram links. The path is parsed separately so
# invite links (joinchat, +, /c/) can be rejected with a clear rule.
URL_RE = re.compile(
    r"(?i)(?:(?:https?://)?"
    r"(?P<domain>t\.me|telegram\.me|eitaa\.com|ble\.ir|rubika\.ir|instagram\.com)"
    r"/)(?P<path>[^\s<>\"'()\[\]{}]+)"
)

HANDLE_PATTERN = re.compile(r"^[a-z][a-z0-9_]{3,31}$")

PLATFORM_BY_DOMAIN = {
    "t.me": AdminHandle.Platform.TELEGRAM,
    "telegram.me": AdminHandle.Platform.TELEGRAM,
    "eitaa.com": AdminHandle.Platform.EITAA,
    "ble.ir": AdminHandle.Platform.BALE,
    "rubika.ir": AdminHandle.Platform.RUBIKA,
    "instagram.com": AdminHandle.Platform.INSTAGRAM,
}

# Paths that are never handles (invite links, media pages, etc.).
RESERVED_PATHS = {
    "joinchat",
    "c",
    "s",
    "addstickers",
    "share",
    "proxy",
    "p",
    "reel",
    "reels",
    "stories",
    "explore",
    "accounts",
    "tv",
}

CONFIDENCE_WORDS = (
    "ادمین",
    "مدیر",
    "سفارش",
    "ثبت سفارش",
    "پشتیبانی",
    "ارتباط",
    "تماس",
    "پیام",
)

# A handle containing one of these is very likely to be a real admin/contact.
LIKELY_HANDLE_WORDS = (
    "admin",
    "adm",
    "modir",
    "support",
    "order",
    "poshtiban",
    "sefaresh",
    "sup",
)

# If the context line contains one of these but none of the strong words
# below, the handle is probably a channel/link/credit rather than an admin.
UNLIKELY_CONTEXT_WORDS = (
    "رضایت",
    "کانال",
    "آدرس",
    "لینک",
    "ویترین",
    "گالری",
    "سایت",
    "اپلیکیشن",
    "دانلود",
    "عکس",
    "اعتبار",
    "ورود",
)

UNLIKELY_STRONG_WORDS = (
    "ادمین",
    "مدیر",
    "سفارش",
    "پشتیبانی",
    "ارتباط",
    "تماس",
)

_CONFIDENCE_RANK = {
    ChannelAdmin.Confidence.UNLIKELY: 0,
    ChannelAdmin.Confidence.SUSPECTED: 1,
    ChannelAdmin.Confidence.LIKELY: 2,
}

_CONTEXT_LIMIT = 500
_TRAILING_PUNCTUATION = ".,;:!?؟،»«\"'`"


@dataclass
class AdminCandidate:
    platform: str
    handle: str
    source: str
    confidence: str
    context: str

    @property
    def key(self) -> tuple[str, str]:
        return (self.platform, self.handle)


@dataclass
class ExtractionReport:
    channels_scanned: int = 0
    bios_scanned: int = 0
    posts_scanned: int = 0
    candidates: int = 0
    admins_created: int = 0
    relations_created: int = 0
    relations_updated: int = 0
    preserved: int = 0
    skipped_rejected: int = 0
    skipped_own: int = 0
    blocked: int = 0
    bots: int = 0
    by_platform: Counter = field(default_factory=Counter)
    by_confidence: Counter = field(default_factory=Counter)
    elapsed: float = 0.0

    def to_dict(self) -> dict:
        return {
            "channels_scanned": self.channels_scanned,
            "bios_scanned": self.bios_scanned,
            "posts_scanned": self.posts_scanned,
            "candidates": self.candidates,
            "admins_created": self.admins_created,
            "relations_created": self.relations_created,
            "relations_updated": self.relations_updated,
            "preserved": self.preserved,
            "skipped_rejected": self.skipped_rejected,
            "skipped_own": self.skipped_own,
            "blocked": self.blocked,
            "bots": self.bots,
            "by_platform": dict(self.by_platform),
            "by_confidence": dict(self.by_confidence),
            "elapsed": round(self.elapsed, 3),
        }


# --- Normalisation ----------------------------------------------------------


def normalize_handle(value: str | None) -> str | None:
    """Return a valid normalized handle or ``None``.

    Rules: lowercase, no ``@``, only ``a-z0-9_``, 4–32 characters, and the
    first character must be a letter.
    """
    if not value:
        return None
    text = str(value).strip()
    text = text.split("?", 1)[0].split("#", 1)[0]
    text = text.strip().strip("@").rstrip(_TRAILING_PUNCTUATION)
    text = text.strip("@").lower()
    if not HANDLE_PATTERN.fullmatch(text):
        return None
    return text


def _comparison_key(value: str | None) -> str:
    """Loose key used only to compare against the channel's own id."""
    if not value:
        return ""
    text = str(value).strip().lower().lstrip("@")
    text = text.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    return text.lstrip("@")


def _looks_like_own_channel(handle: str, own: str) -> bool:
    """True when the handle is clearly derived from the channel's own id."""
    if not own or len(own) < 4:
        return False
    return own in handle or handle in own


def _confidence_for(
    line: str,
    handle: str,
    own: str = "",
    source: str = ChannelAdmin.Source.BIO,
) -> str:
    """Return the confidence for one handle/context pair.

    Post results are always ``suspected`` by design. For bios:

    * a handle containing an admin/manager/support/order word is ``likely``;
    * an explicit ادمین/مدیر/سفارش/پشتیبانی/ارتباط/تماس word in the context
      line is also ``likely`` and overrides the own-channel rule;
    * a handle that names its own channel is ``unlikely`` only when no such
      admin signal exists;
    * a context line that only talks about a channel/link/credit (without an
      admin/order word) is ``unlikely``.
    """
    if source == ChannelAdmin.Source.POSTS:
        return ChannelAdmin.Confidence.SUSPECTED
    lowered = handle.lower()
    if any(word in lowered for word in LIKELY_HANDLE_WORDS):
        return ChannelAdmin.Confidence.LIKELY
    # An explicit admin/manager/support word in the context line is a stronger
    # signal than the handle looking like the channel's own id. Only when no
    # such word exists does the own-channel rule downgrade the handle.
    has_strong_word = any(word in line for word in UNLIKELY_STRONG_WORDS)
    if has_strong_word:
        return ChannelAdmin.Confidence.LIKELY
    if _looks_like_own_channel(lowered, own):
        return ChannelAdmin.Confidence.UNLIKELY
    has_unlikely_word = any(
        word in line for word in UNLIKELY_CONTEXT_WORDS
    )
    if has_unlikely_word:
        return ChannelAdmin.Confidence.UNLIKELY
    if any(word in line for word in CONFIDENCE_WORDS):
        return ChannelAdmin.Confidence.LIKELY
    return ChannelAdmin.Confidence.SUSPECTED


def _stronger_confidence(first: str, second: str) -> str:
    if _CONFIDENCE_RANK.get(second, 1) > _CONFIDENCE_RANK.get(first, 1):
        return second
    return first


def _context(line: str) -> str:
    cleaned = " ".join(line.split())
    return cleaned[:_CONTEXT_LIMIT]


def _url_handles(text: str) -> Iterable[tuple[str, str]]:
    """Yield ``(platform, handle)`` pairs found in supported URLs."""
    for match in URL_RE.finditer(text):
        domain = match.group("domain").lower()
        platform = PLATFORM_BY_DOMAIN.get(domain)
        if platform is None:
            continue
        path = match.group("path").strip()
        segment = re.split(r"[/?#]", path, maxsplit=1)[0]
        segment = segment.strip().strip("@").rstrip(_TRAILING_PUNCTUATION)
        lowered = segment.lower()
        if not segment or lowered in RESERVED_PATHS or lowered.startswith("+"):
            continue
        handle = normalize_handle(segment)
        if handle:
            yield platform, handle


def _bare_handles(text: str) -> Iterable[str]:
    for match in HANDLE_RE.finditer(text):
        handle = normalize_handle(match.group(1))
        if handle:
            yield handle


def extract_handles(
    text: str,
    channel_id: str = "",
    source: str = ChannelAdmin.Source.BIO,
) -> list[AdminCandidate]:
    """Return de-duplicated candidates found in one text.

    Handles on the same line inherit that line's confidence and context. The
    channel's own id is always ignored.
    """
    if not text:
        return []
    own = _comparison_key(channel_id)
    found: dict[tuple[str, str], AdminCandidate] = {}
    for raw_line in str(text).splitlines() or [str(text)]:
        line = raw_line.strip()
        if not line:
            continue
        context = _context(line)
        pairs: list[tuple[str, str]] = list(_url_handles(line))
        pairs.extend(
            (AdminHandle.Platform.TELEGRAM, handle)
            for handle in _bare_handles(line)
        )
        for platform, handle in pairs:
            if own and handle == own:
                continue
            confidence = _confidence_for(line, handle, own, source)
            key = (platform, handle)
            candidate = found.get(key)
            if candidate is None:
                found[key] = AdminCandidate(
                    platform=platform,
                    handle=handle,
                    source=source,
                    confidence=confidence,
                    context=context,
                )
            else:
                # A bio line is more useful than a post line; the strongest
                # confidence wins when the same handle appears more than once.
                if source == ChannelAdmin.Source.BIO and candidate.source != source:
                    candidate.source = source
                    candidate.context = context
                candidate.confidence = _stronger_confidence(
                    candidate.confidence, confidence
                )
                if not candidate.context:
                    candidate.context = context
    return list(found.values())


# --- Blocklist --------------------------------------------------------------


class BlocklistMatcher:
    """Match handles against the small user-managed blocklist."""

    def __init__(self, entries: Iterable[AdminBlocklist] | None = None):
        self.exact: set[str] = set()
        self.contains: list[str] = []
        for entry in entries or ():
            pattern = (entry.pattern or "").strip().lower().lstrip("@")
            if not pattern:
                continue
            if entry.match_type == AdminBlocklist.MatchType.CONTAINS:
                self.contains.append(pattern)
            else:
                self.exact.add(pattern)

    @property
    def is_empty(self) -> bool:
        return not self.exact and not self.contains

    def matches(self, handle: str | None) -> bool:
        if not handle:
            return False
        lowered = handle.lower()
        if lowered in self.exact:
            return True
        return any(pattern in lowered for pattern in self.contains)

    def as_q(self):
        query = Q()
        if self.exact:
            query |= Q(handle__in=sorted(self.exact))
        for pattern in self.contains:
            query |= Q(handle__icontains=pattern)
        return query


def load_blocklist_matcher() -> BlocklistMatcher:
    return BlocklistMatcher(AdminBlocklist.objects.all())


# --- Database upsert --------------------------------------------------------


def _chunked(values: list, size: int = 500):
    for index in range(0, len(values), size):
        yield values[index : index + size]


def _admin_map(keys: set[tuple[str, str]]) -> dict[tuple[str, str], AdminHandle]:
    handles = {handle for _platform, handle in keys}
    result: dict[tuple[str, str], AdminHandle] = {}
    for chunk in _chunked(sorted(handles)):
        for admin in AdminHandle.objects.filter(handle__in=chunk):
            result[(admin.platform, admin.handle)] = admin
    return result


def _create_missing_admins(
    keys: set[tuple[str, str]],
    cache: dict[tuple[str, str], AdminHandle] | None = None,
) -> tuple[int, dict]:
    cache = cache if cache is not None else {}
    existing = {key: cache[key] for key in keys if key in cache}
    missing_keys = {
        key for key in keys if key not in existing
    }
    if missing_keys:
        AdminHandle.objects.bulk_create(
            [
                AdminHandle(
                    platform=platform,
                    handle=handle,
                    is_bot=handle.endswith("bot"),
                )
                for platform, handle in missing_keys
            ],
            batch_size=500,
            ignore_conflicts=True,
        )
        existing.update(_admin_map(missing_keys))
    if cache is not None:
        cache.update(existing)
    return len(missing_keys), existing


def _relations_map(channel_ids: list[int], admin_ids: list[int]) -> dict:
    result = {}
    admin_set = set(admin_ids)
    for channel_chunk in _chunked(channel_ids, 500):
        relations = ChannelAdmin.objects.filter(channel_id__in=channel_chunk)
        for relation in relations.only(
            "id", "channel_id", "admin_id", "platform", "source",
            "confidence", "status", "context",
        ):
            if relation.admin_id in admin_set:
                result[(relation.channel_id, relation.admin_id)] = relation
    return result


def extract_admins(
    *,
    scan_posts: bool = False,
    progress: Callable[[int, int], None] | None = None,
    channel_queryset=None,
) -> ExtractionReport:
    """Scan channels and idempotently upsert admin relations.

    Re-running the extraction never changes a manually confirmed/rejected
    relation and never re-adds a handle whose admin or relation is rejected.
    """
    started = time.perf_counter()
    report = ExtractionReport()
    queryset = channel_queryset if channel_queryset is not None else Channel.objects.all()
    total = queryset.count()
    batch_size = 2500
    processed = 0
    admin_cache: dict[tuple[str, str], AdminHandle] = {}
    blocklist = load_blocklist_matcher()

    with transaction.atomic():
        offset = 0
        while True:
            channels = list(
                queryset.order_by("id").values("id", "channel_id", "bio")[
                    offset : offset + batch_size
                ]
            )
            if not channels:
                break
            offset += len(channels)
            processed += len(channels)

            candidates_by_channel: dict[int, dict[tuple[str, str], AdminCandidate]] = {}
            for channel in channels:
                report.channels_scanned += 1
                if channel["bio"]:
                    report.bios_scanned += 1
                found = extract_handles(
                    channel["bio"] or "",
                    channel["channel_id"],
                    ChannelAdmin.Source.BIO,
                )
                if found:
                    candidates_by_channel[channel["id"]] = {item.key: item for item in found}

            if scan_posts and channels:
                channel_ids = [channel["id"] for channel in channels]
                channel_by_pk = {
                    channel["id"]: channel["channel_id"] for channel in channels
                }
                posts = (
                    Post.objects.filter(channel_id__in=channel_ids)
                    .exclude(text="")
                    .values_list("channel_id", "text")
                )
                for channel_pk, text in posts.iterator(chunk_size=2000):
                    report.posts_scanned += 1
                    channel_id = channel_by_pk.get(channel_pk, "")
                    found = extract_handles(
                        text, channel_id, ChannelAdmin.Source.POSTS
                    )
                    if not found:
                        continue
                    bucket = candidates_by_channel.setdefault(channel_pk, {})
                    for item in found:
                        current = bucket.get(item.key)
                        if current is None:
                            bucket[item.key] = item
                        else:
                            current.confidence = _stronger_confidence(
                                current.confidence, item.confidence
                            )
                            if not current.context:
                                current.context = item.context

            if not candidates_by_channel:
                if progress:
                    progress(processed, total)
                continue

            keys = {
                key
                for bucket in candidates_by_channel.values()
                for key in bucket
            }
            report.candidates += sum(len(bucket) for bucket in candidates_by_channel.values())
            created_admins, admins = _create_missing_admins(keys, admin_cache)
            report.admins_created += created_admins

            channel_ids = list(candidates_by_channel)
            admin_ids = list({admin.pk for admin in admins.values()})
            existing = _relations_map(channel_ids, admin_ids)

            new_relations: list[ChannelAdmin] = []
            updates: list[ChannelAdmin] = []
            admin_updates: dict[int, AdminHandle] = {}
            blocked_admin_pks: set[int] = set()
            for channel_pk, bucket in candidates_by_channel.items():
                for candidate in bucket.values():
                    admin = admins.get(candidate.key)
                    if admin is None:
                        continue
                    if admin.is_bot:
                        report.bots += 1
                    report.by_platform[candidate.platform] += 1
                    report.by_confidence[candidate.confidence] += 1
                    blocked = blocklist.matches(candidate.handle)
                    if blocked:
                        report.blocked += 1
                        blocked_admin_pks.add(admin.pk)
                        if admin.status != AdminHandle.Status.REJECTED:
                            admin.status = AdminHandle.Status.REJECTED
                            admin_updates[admin.pk] = admin
                    elif admin.status == AdminHandle.Status.REJECTED:
                        report.skipped_rejected += 1
                        continue

                    relation = existing.get((channel_pk, admin.pk))
                    if relation is not None:
                        if blocked:
                            # A blocklist entry is an explicit user action and
                            # overrides a previous manual confirmation.
                            if relation.status != ChannelAdmin.Status.REJECTED:
                                relation.status = ChannelAdmin.Status.REJECTED
                                relation.platform = candidate.platform
                                relation.source = candidate.source
                                relation.confidence = candidate.confidence
                                relation.context = candidate.context
                                updates.append(relation)
                            continue
                        if relation.status != ChannelAdmin.Status.SUSPECTED:
                            report.preserved += 1
                            continue
                        changed = False
                        for field_name in (
                            "platform",
                            "source",
                            "confidence",
                            "context",
                        ):
                            value = getattr(candidate, field_name)
                            if getattr(relation, field_name) != value:
                                setattr(relation, field_name, value)
                                changed = True
                        if changed:
                            updates.append(relation)
                        continue
                    new_relations.append(
                        ChannelAdmin(
                            channel_id=channel_pk,
                            admin=admin,
                            platform=candidate.platform,
                            source=candidate.source,
                            confidence=candidate.confidence,
                            status=(
                                ChannelAdmin.Status.REJECTED
                                if blocked
                                else ChannelAdmin.Status.SUSPECTED
                            ),
                            context=candidate.context,
                        )
                    )

            if admin_updates:
                AdminHandle.objects.bulk_update(
                    list(admin_updates.values()), ["status"], batch_size=500
                )
            if new_relations:
                ChannelAdmin.objects.bulk_create(
                    new_relations, batch_size=500, ignore_conflicts=True
                )
                report.relations_created += len(new_relations)
            if updates:
                ChannelAdmin.objects.bulk_update(
                    updates,
                    [
                        "platform",
                        "source",
                        "confidence",
                        "context",
                        "status",
                    ],
                    batch_size=500,
                )
                report.relations_updated += len(updates)

            if blocked_admin_pks:
                # A blocklist entry is an explicit user action: reject every
                # relation of the matched admin, not only the current channel.
                ChannelAdmin.objects.filter(
                    admin_id__in=blocked_admin_pks
                ).update(status=ChannelAdmin.Status.REJECTED)

            if progress:
                progress(processed, total)

    report.elapsed = time.perf_counter() - started
    return report
