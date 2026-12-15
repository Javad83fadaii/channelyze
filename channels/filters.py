"""Database-side filtering, search and pagination for the channel list.

Everything here builds a single ``Channel`` queryset. Category checks use
``EXISTS`` so a channel is never duplicated by its links, and the only joins
happen inside correlated subqueries. Rows for the current page are the only
objects materialised; categories are fetched in one extra query for those
channels only.

Public entry points
-------------------
``parse_filters(request.GET)``
    Turn the query string into a :class:`ChannelFilters` value.
``filtered_channels(filters)``
    Build the filtered, sorted ``Channel`` queryset (used by exports too).
``run_query(filters)``
    Count, page and serialise one page and measure the database time.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Iterable

from django.db.models import (
    BooleanField,
    Count,
    Exists,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Value,
)
from django.db.models.expressions import RawSQL
from django.db.models.functions import Coalesce

from categories.models import ChannelCategory
from core.text import normalize_fa

from .fts import fts_enabled, fts_fallback_warning
from .models import AdminHandle, Channel, ChannelAdmin, Post

PER_PAGE_CHOICES = (50, 100, 200)
DEFAULT_PER_PAGE = 50
STATUS_VALUES = tuple(choice for choice, _label in Channel.Status.choices)
LEVEL_VALUES = ("both", "strong", "probable")
SEARCH_MODES = ("all", "any", "phrase")
SEARCH_SCOPES = ("name", "bio", "posts")
CATEGORY_LOGIC = ("and", "or", "exclude")
VIEW_NULL_MODES = ("auto", "exclude", "include", "only")
SORT_FIELDS = ("members", "view_percent", "name", "channel_id", "status", "is_shop")


# --- Parsing helpers --------------------------------------------------------


def _split_values(raw_values) -> list[str]:
    values: list[str] = []
    for raw in raw_values:
        for part in str(raw).split(","):
            part = part.strip()
            if part:
                values.append(part)
    return values


def _get_list(get, key: str) -> list[str]:
    if hasattr(get, "getlist"):
        return _split_values(get.getlist(key))
    raw = get.get(key)
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return _split_values(raw)
    return _split_values([raw])


def _as_float(value):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value):
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _first(get, key: str, default: str = "") -> str:
    value = get.get(key) if hasattr(get, "get") else None
    if value is None:
        return default
    return str(value).strip()


def _parse_number(
    get,
    key: str,
    label: str,
    warnings: list[str],
    *,
    integer: bool = False,
    minimum: float | None = 0,
):
    """Read a numeric GET field, warn once and ignore invalid input."""
    raw = get.get(key) if hasattr(get, "get") else None
    text = "" if raw is None else str(raw).strip()
    if not text:
        return None
    try:
        value = int(text) if integer else float(text)
    except (TypeError, ValueError):
        warnings.append(f"«{label}» باید عدد باشد؛ نادیده گرفته شد.")
        return None
    if minimum is not None and value < minimum:
        warnings.append(f"«{label}» نمی‌تواند منفی باشد؛ نادیده گرفته شد.")
        return None
    return value


# --- Filter state -----------------------------------------------------------


@dataclass
class ChannelFilters:
    """Validated filter state for one channel-list request."""

    view_min: float | None = None
    view_max: float | None = None
    view_null: str = "auto"
    members_min: int | None = None
    members_max: int | None = None
    statuses: list[str] = field(default_factory=list)

    categories: list[int] = field(default_factory=list)
    category_logic: str = "and"
    category_exact: bool = False
    main_only: bool = False
    level: str = "both"
    category_min: int | None = None
    category_max: int | None = None
    uncategorized: bool = False
    shop: str = "all"

    query: str = ""
    search_scopes: list[str] = field(default_factory=list)
    search_mode: str = "all"

    admin_query: str = ""
    shared_admin: bool = False

    sort: str = "members"
    direction: str = "desc"
    page: int = 1
    per_page: int = DEFAULT_PER_PAGE

    # Non-fatal problems found while parsing the query string. They are
    # surfaced in ``QueryResult.warnings`` instead of silently emptying the
    # result page.
    warnings: list[str] = field(default_factory=list)

    @property
    def query_norm(self) -> str:
        return normalize_fa(self.query)

    @property
    def has_view_range(self) -> bool:
        return self.view_min is not None or self.view_max is not None

    @property
    def has_search(self) -> bool:
        return bool(self.query_norm)

    @classmethod
    def from_query(cls, get) -> "ChannelFilters":
        filters = cls()
        filters.view_min = _parse_number(
            get, "vmin", "حداقل درصد بازدید", filters.warnings
        )
        filters.view_max = _parse_number(
            get, "vmax", "حداکثر درصد بازدید", filters.warnings
        )
        raw_null = _first(get, "vnull", "auto") or "auto"
        filters.view_null = raw_null if raw_null in VIEW_NULL_MODES else "auto"
        filters.members_min = _parse_number(
            get, "mmin", "حداقل اعضا", filters.warnings, integer=True
        )
        filters.members_max = _parse_number(
            get, "mmax", "حداکثر اعضا", filters.warnings, integer=True
        )

        filters.statuses = [
            value for value in _get_list(get, "status") if value in STATUS_VALUES
        ]

        category_ids: list[int] = []
        for value in _get_list(get, "cats"):
            parsed = _as_int(value)
            if parsed is not None:
                category_ids.append(parsed)
        filters.categories = list(dict.fromkeys(category_ids))

        raw_logic = _first(get, "cat_logic", "and") or "and"
        filters.category_logic = (
            raw_logic if raw_logic in CATEGORY_LOGIC else "and"
        )
        filters.category_exact = _first(get, "cat_exact") in {
            "1",
            "on",
            "true",
            "yes",
        }
        filters.main_only = _first(get, "cat_main") in {"1", "on", "true", "yes"}
        raw_level = _first(get, "level", "both") or "both"
        filters.level = raw_level if raw_level in LEVEL_VALUES else "both"
        filters.category_min = _parse_number(
            get, "cat_min", "حداقل تعداد دسته", filters.warnings, integer=True
        )
        filters.category_max = _parse_number(
            get, "cat_max", "حداکثر تعداد دسته", filters.warnings, integer=True
        )
        filters.uncategorized = _first(get, "uncategorized") in {
            "1",
            "on",
            "true",
            "yes",
        }
        raw_shop = _first(get, "shop", "all") or "all"
        filters.shop = raw_shop if raw_shop in {"all", "yes", "no"} else "all"

        # --- Non-fatal combinations -------------------------------------
        if filters.category_exact:
            if filters.category_logic != "and":
                filters.warnings.append(
                    "با فعال بودن «فقط دقیقاً همین دسته‌ها»، منطق دسته‌ها "
                    "نادیده گرفته می‌شود و تطبیق همیشه AND است."
                )
                filters.category_logic = "and"
            if not filters.categories:
                filters.warnings.append(
                    "برای «فقط دقیقاً همین دسته‌ها» حداقل یک دسته انتخاب کنید."
                )

        if filters.uncategorized and filters.categories:
            filters.warnings.append(
                "«فقط بدون دسته» با انتخاب دسته همزمان قابل استفاده نیست؛ "
                "فیلتر دسته نادیده گرفته شد."
            )

        if filters.view_null == "only" and filters.has_view_range:
            filters.warnings.append(
                "حالت «فقط بدون درصد بازدید» با بازهٔ درصد بازدید همزمان "
                "قابل استفاده نیست؛ بازه نادیده گرفته شد."
            )
            filters.view_min = None
            filters.view_max = None

        if (
            filters.view_min is not None
            and filters.view_max is not None
            and filters.view_min > filters.view_max
        ):
            filters.warnings.append(
                "بازهٔ درصد بازدید معکوس است (حداقل بیشتر از حداکثر)؛ "
                "نتیجه‌ای برای این بازه وجود ندارد."
            )
        if (
            filters.members_min is not None
            and filters.members_max is not None
            and filters.members_min > filters.members_max
        ):
            filters.warnings.append(
                "بازهٔ تعداد اعضا معکوس است (حداقل بیشتر از حداکثر)؛ "
                "نتیجه‌ای برای این بازه وجود ندارد."
            )
        if (
            filters.category_min is not None
            and filters.category_max is not None
            and filters.category_min > filters.category_max
        ):
            filters.warnings.append(
                "بازهٔ تعداد دسته معکوس است (حداقل بیشتر از حداکثر)؛ "
                "نتیجه‌ای برای این بازه وجود ندارد."
            )

        filters.query = _first(get, "q")
        scopes = [value for value in _get_list(get, "scope") if value in SEARCH_SCOPES]
        filters.search_scopes = list(dict.fromkeys(scopes))
        if filters.query and not filters.search_scopes:
            filters.search_scopes = list(SEARCH_SCOPES)
        raw_mode = _first(get, "mode", "all") or "all"
        filters.search_mode = raw_mode if raw_mode in SEARCH_MODES else "all"

        filters.admin_query = _first(get, "admin").lstrip("@").strip()
        filters.shared_admin = _first(get, "shared_admin") in {
            "1",
            "on",
            "true",
            "yes",
        }

        raw_sort = _first(get, "sort", "members") or "members"
        filters.sort = raw_sort if raw_sort in SORT_FIELDS else "members"
        raw_dir = _first(get, "dir", "") or ""
        if raw_dir in {"asc", "desc"}:
            filters.direction = raw_dir
        else:
            filters.direction = (
                "asc" if filters.sort in {"name", "channel_id", "status"} else "desc"
            )

        page = _as_int(get.get("page"))
        filters.page = max(1, page) if page else 1
        per_page = _as_int(get.get("per_page"))
        filters.per_page = (
            per_page if per_page in PER_PAGE_CHOICES else DEFAULT_PER_PAGE
        )
        return filters

    def to_dict(self) -> dict:
        """JSON-safe snapshot (used by the API and tests)."""
        return {
            "vmin": self.view_min,
            "vmax": self.view_max,
            "vnull": self.view_null,
            "mmin": self.members_min,
            "mmax": self.members_max,
            "status": list(self.statuses),
            "cats": list(self.categories),
            "cat_logic": self.category_logic,
            "cat_exact": self.category_exact,
            "cat_main": self.main_only,
            "level": self.level,
            "cat_min": self.category_min,
            "cat_max": self.category_max,
            "uncategorized": self.uncategorized,
            "shop": self.shop,
            "q": self.query,
            "scope": list(self.search_scopes),
            "mode": self.search_mode,
            "admin": self.admin_query,
            "shared_admin": self.shared_admin,
            "sort": self.sort,
            "dir": self.direction,
            "page": self.page,
            "per_page": self.per_page,
        }


def parse_filters(get) -> ChannelFilters:
    return ChannelFilters.from_query(get)


# --- Search helpers ---------------------------------------------------------


def _like_condition(field_name: str, tokens: list[str], mode: str) -> Q:
    lookup = f"{field_name}__icontains"
    if mode == "phrase":
        return Q(**{lookup: " ".join(tokens)})
    if mode == "any":
        condition = Q()
        for token in tokens:
            condition |= Q(**{lookup: token})
        return condition
    condition = Q()
    for token in tokens:
        condition &= Q(**{lookup: token})
    return condition


def _fts_quote(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


def _fts_expression(tokens: list[str], mode: str) -> str:
    if mode == "phrase":
        return _fts_quote(" ".join(tokens))
    joined = " OR " if mode == "any" else " AND "
    return joined.join(_fts_quote(token) for token in tokens)


_POST_FTS_SQL = (
    '"channels_channel"."id" IN ('
    "SELECT p.channel_id FROM channels_post p "
    "WHERE p.id IN ("
    "SELECT rowid FROM channels_post_fts "
    "WHERE channels_post_fts MATCH %s))"
)


def _post_search_condition(tokens: list[str], mode: str) -> Q:
    """FTS5 EXISTS when available, otherwise an ORM LIKE ``Exists``.

    The trigram tokenizer cannot answer terms shorter than three characters,
    so those queries deliberately use the LIKE path. Name and bio search use
    ``icontains`` and therefore behave identically.
    """
    if fts_enabled() and all(len(token) >= 3 for token in tokens):
        expression = _fts_expression(tokens, mode)
        return Q(
            RawSQL(
                _POST_FTS_SQL, [expression], output_field=BooleanField()
            )
        )
    posts = Post.objects.filter(channel=OuterRef("pk")).filter(
        _like_condition("text_norm", tokens, mode)
    )
    return Q(Exists(posts))


def _search_condition(filters: ChannelFilters) -> Q | None:
    normalized = filters.query_norm
    tokens = normalized.split()
    if not tokens:
        return None
    scopes = set(filters.search_scopes or SEARCH_SCOPES)
    combined: Q | None = None
    if "name" in scopes:
        condition = _like_condition("name_norm", tokens, filters.search_mode)
        combined = condition if combined is None else combined | condition
    if "bio" in scopes:
        condition = _like_condition("bio_norm", tokens, filters.search_mode)
        combined = condition if combined is None else combined | condition
    if "posts" in scopes:
        if not fts_enabled():
            warning = fts_fallback_warning()
            if warning and warning not in filters.warnings:
                filters.warnings.append(warning)
        condition = _post_search_condition(tokens, filters.search_mode)
        combined = condition if combined is None else combined | condition
    return combined


# --- Query building ---------------------------------------------------------


def _active_link_q(filters: ChannelFilters) -> Q:
    """One shared definition of an active category link.

    ``cat_min``/``cat_max``, "uncategorized" and the category match filters
    must all agree on what counts. An active link is never excluded and, when
    the user chose a level, has that level.
    """
    condition = Q(is_excluded=False)
    if filters.level in {"strong", "probable"}:
        condition &= Q(level=filters.level)
    return condition


def _link_scope(filters: ChannelFilters) -> Q:
    """Active links used for matching selected categories (plus rank=1)."""
    scope = _active_link_q(filters)
    if filters.main_only:
        scope &= Q(rank=1)
    return scope


def filtered_channels(filters: ChannelFilters):
    """Return the filtered and sorted Channel queryset."""
    queryset = Channel.objects.all()

    if filters.view_null == "include":
        # Rows inside the range plus every NULL row.
        range_condition = Q()
        if filters.view_min is not None:
            range_condition &= Q(view_percent__gte=filters.view_min)
        if filters.view_max is not None:
            range_condition &= Q(view_percent__lte=filters.view_max)
        if filters.view_min is not None or filters.view_max is not None:
            queryset = queryset.filter(
                range_condition | Q(view_percent__isnull=True)
            )
    else:
        if filters.view_min is not None and filters.view_null != "only":
            queryset = queryset.filter(view_percent__gte=filters.view_min)
        if filters.view_max is not None and filters.view_null != "only":
            queryset = queryset.filter(view_percent__lte=filters.view_max)

        if filters.view_null == "only":
            queryset = queryset.filter(view_percent__isnull=True)
        elif filters.view_null == "exclude":
            queryset = queryset.filter(view_percent__isnull=False)
        elif filters.view_null == "auto" and filters.has_view_range:
            queryset = queryset.filter(view_percent__isnull=False)

    if filters.members_min is not None:
        queryset = queryset.filter(members__gte=filters.members_min)
    if filters.members_max is not None:
        queryset = queryset.filter(members__lte=filters.members_max)

    if filters.statuses:
        queryset = queryset.filter(status__in=filters.statuses)

    match_scope = _link_scope(filters)
    # "Uncategorized" wins over the category picker; parse_filters emits a
    # warning when both are supplied, so the user is never silently empty.
    if not filters.uncategorized:
        if filters.categories:
            if filters.category_logic == "and" or filters.category_exact:
                for category_id in filters.categories:
                    queryset = queryset.filter(
                        Exists(
                            ChannelCategory.objects.filter(
                                channel=OuterRef("pk"), category_id=category_id
                            ).filter(match_scope)
                        )
                    )
                if filters.category_exact:
                    # "Only these categories": every non-excluded link counts,
                    # including links whose level/rank is outside match_scope.
                    # Otherwise adding level=strong could return MORE rows.
                    exact_count = (
                        ChannelCategory.objects.filter(
                            channel=OuterRef("pk"), is_excluded=False
                        )
                        .values("channel")
                        .annotate(total=Count("category", distinct=True))
                        .values("total")
                    )
                    queryset = queryset.alias(
                        _exact_category_count=Coalesce(
                            Subquery(exact_count, output_field=IntegerField()),
                            Value(0),
                        )
                    ).filter(_exact_category_count=len(filters.categories))
            elif filters.category_logic == "exclude":
                queryset = queryset.filter(
                    ~Exists(
                        ChannelCategory.objects.filter(
                            channel=OuterRef("pk"),
                            category_id__in=filters.categories,
                        ).filter(match_scope)
                    )
                )
            else:
                queryset = queryset.filter(
                    Exists(
                        ChannelCategory.objects.filter(
                            channel=OuterRef("pk"),
                            category_id__in=filters.categories,
                        ).filter(match_scope)
                    )
                )
        elif filters.main_only:
            # "Main category" alone still means "has a rank=1 link", even
            # when no category is selected.
            queryset = queryset.filter(
                Exists(
                    ChannelCategory.objects.filter(
                        channel=OuterRef("pk")
                    ).filter(match_scope)
                )
            )
        elif (
            filters.level in {"strong", "probable"}
            and filters.category_min is None
            and filters.category_max is None
        ):
            # Level alone means "has at least one link of this level". When
            # a count range is present, the count itself is authoritative so
            # that a channel with zero such links can satisfy "at most N".
            queryset = queryset.filter(
                Exists(
                    ChannelCategory.objects.filter(
                        channel=OuterRef("pk")
                    ).filter(match_scope)
                )
            )

    if filters.uncategorized:
        active_links = ChannelCategory.objects.filter(
            channel=OuterRef("pk")
        ).filter(_active_link_q(filters))
        queryset = queryset.filter(~Exists(active_links))

    if filters.category_min is not None or filters.category_max is not None:
        count_subquery = (
            ChannelCategory.objects.filter(channel=OuterRef("pk"))
            .filter(_active_link_q(filters))
            .values("channel")
            .annotate(total=Count("category", distinct=True))
            .values("total")
        )
        queryset = queryset.alias(
            _category_count=Coalesce(
                Subquery(count_subquery, output_field=IntegerField()), Value(0)
            )
        )
        if filters.category_min is not None:
            queryset = queryset.filter(_category_count__gte=filters.category_min)
        if filters.category_max is not None:
            queryset = queryset.filter(_category_count__lte=filters.category_max)

    if filters.shop == "yes":
        queryset = queryset.filter(is_shop=True)
    elif filters.shop == "no":
        queryset = queryset.filter(is_shop=False)

    if filters.admin_query:
        admin_links = ChannelAdmin.objects.filter(
            channel=OuterRef("pk"),
            admin__handle__icontains=filters.admin_query.lower(),
            admin__is_bot=False,
        ).exclude(admin__status=AdminHandle.Status.REJECTED)
        queryset = queryset.filter(Exists(admin_links))

    if filters.shared_admin:
        shared_admin_ids = (
            AdminHandle.objects.filter(is_bot=False)
            .exclude(status=AdminHandle.Status.REJECTED)
            .annotate(_shared_total=Count("channel_links__channel", distinct=True))
            .filter(_shared_total__gte=2)
            .values("pk")
        )
        shared_links = ChannelAdmin.objects.filter(
            channel=OuterRef("pk"),
            admin_id__in=shared_admin_ids,
        )
        queryset = queryset.filter(Exists(shared_links))

    search_condition = _search_condition(filters)
    if search_condition is not None:
        queryset = queryset.filter(search_condition)

    return sort_queryset(queryset, filters)


def sort_queryset(queryset, filters: ChannelFilters):
    field = filters.sort
    descending = filters.direction == "desc"
    if field in {"members", "view_percent"}:
        ordering = (
            F(field).desc(nulls_last=True)
            if descending
            else F(field).asc(nulls_last=True)
        )
    elif field == "name":
        ordering = F("name_norm").desc() if descending else F("name_norm").asc()
    elif field == "is_shop":
        ordering = F("is_shop").desc() if descending else F("is_shop").asc()
    else:
        ordering = F(field).desc() if descending else F(field).asc()
    return queryset.order_by(ordering, "id")


# --- Row serialisation ------------------------------------------------------


def view_null_reason(channel: Channel) -> str:
    """Human reason for a NULL view percentage."""
    if channel.status == Channel.Status.LOW_ACTIVITY:
        return "کم‌فعال"
    if channel.status == Channel.Status.NO_DATA:
        return "بدون داده"
    if channel.status == Channel.Status.NOT_FOUND:
        return "موجود نیست"
    if channel.avg_views_old is None:
        return "کمتر از ۳ پست قدیمی"
    return "بدون داده"


def categories_for_channels(channel_ids: Iterable[int]) -> dict[int, list[dict]]:
    """One query for all category badges of the given channels."""
    ids = list(channel_ids)
    if not ids:
        return {}
    links = (
        ChannelCategory.objects.filter(
            channel_id__in=ids, is_excluded=False
        )
        .select_related("category")
        .order_by("channel_id", "rank", "category__name")
    )
    result: dict[int, list[dict]] = {}
    for link in links:
        result.setdefault(link.channel_id, []).append(
            {
                "id": link.category_id,
                "name": link.category.name,
                "color": link.category.color,
                "score": round(link.score, 2),
                "level": link.level,
                "source_type": link.source_type,
                "source": link.source,
                "is_main": link.rank == 1,
                "rank": link.rank,
            }
        )
    return result


def serialize_channel(channel: Channel, categories: list[dict]) -> dict:
    main_category = next(
        (item for item in categories if item.get("is_main")),
        categories[0] if categories else None,
    )
    return {
        "id": channel.pk,
        "channel_id": channel.channel_id,
        "name": channel.name or channel.channel_id,
        "bio": channel.bio,
        "bio_short": (channel.bio or "")[:160],
        "members": channel.members,
        "view_percent": (
            round(channel.view_percent, 2)
            if channel.view_percent is not None
            else None
        ),
        "view_reason": (
            view_null_reason(channel) if channel.view_percent is None else ""
        ),
        "status": channel.status,
        "status_label": channel.get_status_display() if channel.status else "",
        "is_shop": channel.is_shop,
        "categories": categories,
        "main_category": main_category["name"] if main_category else "",
    }


@dataclass
class QueryResult:
    rows: list[dict]
    total: int
    page: int
    per_page: int
    pages: int
    elapsed_ms: float
    warnings: list[str] = field(default_factory=list)
    filters: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "rows": self.rows,
            "total": self.total,
            "page": self.page,
            "per_page": self.per_page,
            "pages": self.pages,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "warnings": list(self.warnings),
            "filters": self.filters,
        }


def run_query(filters: ChannelFilters) -> QueryResult:
    """Count, fetch the requested page and serialise it with real timings."""
    started = time.perf_counter()
    queryset = filtered_channels(filters)
    total = queryset.count()

    offset = (filters.page - 1) * filters.per_page
    page_channels = list(queryset[offset : offset + filters.per_page])
    category_map = categories_for_channels(channel.pk for channel in page_channels)

    rows = [
        serialize_channel(channel, category_map.get(channel.pk, []))
        for channel in page_channels
    ]
    elapsed_ms = (time.perf_counter() - started) * 1000

    pages = math.ceil(total / filters.per_page) if filters.per_page else 0
    # Keep the pager readable for an empty result ("صفحه ۱ از ۱").
    pages = max(1, pages)
    warnings = list(dict.fromkeys(filters.warnings))
    if total > 100_000:
        warnings.append(
            "نتیجه بیش از ۱۰۰٬۰۰۰ ردیف است؛ خروجی ممکن است حجیم شود."
        )

    return QueryResult(
        rows=rows,
        total=total,
        page=filters.page,
        per_page=filters.per_page,
        pages=pages,
        elapsed_ms=elapsed_ms,
        warnings=warnings,
        filters=filters.to_dict(),
    )
