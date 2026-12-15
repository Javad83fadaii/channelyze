"""Database-side filtering, sorting and pagination for the admin list."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from django.conf import settings
from django.db.models import (
    Count,
    Exists,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
)
from django.db.models.functions import Coalesce

from categories.models import ChannelCategory
from channels.models import AdminHandle, ChannelAdmin

PER_PAGE_CHOICES = (25, 50, 100, 200)
DEFAULT_PER_PAGE = 50
SORT_FIELDS = (
    "handle",
    "channel_count",
    "category_count",
    "members_total",
    "shop_count",
    "status",
    "platform",
)
STATUS_VALUES = tuple(value for value, _label in AdminHandle.Status.choices)
PLATFORM_VALUES = tuple(value for value, _label in AdminHandle.Platform.choices)
CATEGORY_BASES = ("main", "all")
SOURCE_VALUES = ("bio", "posts", "all")
DEFAULT_SOURCE = "bio"
DEFAULT_SHARED_THRESHOLD = int(
    getattr(settings, "ADMIN_SHARED_ACCOUNT_THRESHOLD", 50)
)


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


def _get_list(get, key: str) -> list[str]:
    if hasattr(get, "getlist"):
        raw = get.getlist(key)
    else:
        value = get.get(key)
        raw = [] if value is None else [value]
    values: list[str] = []
    for item in raw:
        for part in str(item).split(","):
            part = part.strip()
            if part:
                values.append(part)
    return values


@dataclass
class AdminFilters:
    min_channels: int = 1
    statuses: list[str] = field(default_factory=list)
    platform: str = ""
    query: str = ""
    clean: bool = True
    source: str = DEFAULT_SOURCE
    show_unlikely: bool = False
    shared_threshold: int = DEFAULT_SHARED_THRESHOLD
    category_min: int | None = None
    category_basis: str = "main"
    category_strong: bool = False
    categories: list[int] = field(default_factory=list)
    shop_both: bool = False
    category_filters_active: bool = False
    sort: str = "channel_count"
    direction: str = "desc"
    page: int = 1
    per_page: int = DEFAULT_PER_PAGE

    @classmethod
    def from_query(cls, get) -> "AdminFilters":
        filters = cls()
        minimum = _as_int(get.get("min"))
        filters.min_channels = 1 if minimum is None else max(0, minimum)
        filters.statuses = [
            value for value in _get_list(get, "status") if value in STATUS_VALUES
        ]
        platform = _first(get, "platform")
        filters.platform = platform if platform in PLATFORM_VALUES else ""
        filters.query = _first(get, "q").lstrip("@").strip()
        filters.clean = _first(get, "clean", "1") in {"1", "on", "true", "yes"}
        source = _first(get, "source", DEFAULT_SOURCE) or DEFAULT_SOURCE
        filters.source = source if source in SOURCE_VALUES else DEFAULT_SOURCE
        filters.show_unlikely = _first(get, "show_unlikely") in {
            "1",
            "on",
            "true",
            "yes",
        }
        shared_threshold = _as_int(get.get("shared_n"))
        filters.shared_threshold = (
            max(1, shared_threshold)
            if shared_threshold is not None
            else DEFAULT_SHARED_THRESHOLD
        )
        filters.category_min = _as_int(get.get("cat_min"))
        basis = _first(get, "cat_basis", "main") or "main"
        filters.category_basis = basis if basis in CATEGORY_BASES else "main"
        filters.category_strong = _first(get, "cat_strong") in {
            "1",
            "on",
            "true",
            "yes",
        }
        category_ids: list[int] = []
        for value in _get_list(get, "cats"):
            parsed = _as_int(value)
            if parsed is not None:
                category_ids.append(parsed)
        filters.categories = list(dict.fromkeys(category_ids))
        filters.shop_both = _first(get, "shop_both") in {"1", "on", "true", "yes"}
        filters.category_filters_active = bool(
            filters.category_min is not None
            or filters.categories
            or filters.shop_both
        )
        # Diversity filters only make sense across at least two channels.
        if filters.category_filters_active:
            filters.min_channels = max(filters.min_channels, 2)

        raw_sort = _first(get, "sort", "channel_count") or "channel_count"
        filters.sort = raw_sort if raw_sort in SORT_FIELDS else "channel_count"
        raw_dir = _first(get, "dir")
        if raw_dir in {"asc", "desc"}:
            filters.direction = raw_dir
        else:
            filters.direction = (
                "asc" if filters.sort in {"handle", "status", "platform"} else "desc"
            )
        page = _as_int(get.get("page"))
        filters.page = max(1, page) if page else 1
        per_page = _as_int(get.get("per_page"))
        filters.per_page = (
            per_page if per_page in PER_PAGE_CHOICES else DEFAULT_PER_PAGE
        )
        return filters

    def to_dict(self) -> dict:
        return {
            "min": self.min_channels,
            "status": list(self.statuses),
            "platform": self.platform,
            "q": self.query,
            "clean": self.clean,
            "source": self.source,
            "show_unlikely": self.show_unlikely,
            "shared_n": self.shared_threshold,
            "cat_min": self.category_min,
            "cat_basis": self.category_basis,
            "cat_strong": self.category_strong,
            "cats": list(self.categories),
            "shop_both": self.shop_both,
            "sort": self.sort,
            "dir": self.direction,
            "page": self.page,
            "per_page": self.per_page,
        }


def parse_filters(get) -> AdminFilters:
    return AdminFilters.from_query(get)


def _relation_q(filters: AdminFilters, prefix: str = "") -> Q:
    """Visibility conditions shared by every relation-based subquery."""
    query = Q()
    if filters.source == "bio":
        query &= Q(
            **{
                f"{prefix}source__in": [
                    ChannelAdmin.Source.BIO,
                    ChannelAdmin.Source.MANUAL,
                ]
            }
        )
    elif filters.source == "posts":
        query &= Q(**{f"{prefix}source": ChannelAdmin.Source.POSTS})
    if not filters.show_unlikely:
        query &= ~Q(
            **{
                f"{prefix}confidence": ChannelAdmin.Confidence.UNLIKELY
            }
        )
    return query


def _visible_links(filters: AdminFilters):
    return ChannelAdmin.objects.filter(_relation_q(filters))


def _subquery_count(queryset, output_field=IntegerField()):
    return Coalesce(
        Subquery(
            queryset.values("admin")
            .annotate(total=Count("channel", distinct=True))
            .values("total"),
            output_field=output_field,
        ),
        Value(0),
    )


def _category_count_subquery(filters: AdminFilters):
    links = ChannelCategory.objects.filter(
        Q(channel__channel_admins__admin=OuterRef("pk"))
        & _relation_q(filters, "channel__channel_admins__"),
        is_excluded=False,
    )
    if filters.category_basis == "main":
        links = links.filter(rank=1)
    if filters.category_strong:
        links = links.filter(level=ChannelCategory.Level.STRONG)
    return Coalesce(
        Subquery(
            links.values("channel__channel_admins__admin")
            .annotate(total=Count("category", distinct=True))
            .values("total"),
            output_field=IntegerField(),
        ),
        Value(0),
    )


def _members_subquery(filters: AdminFilters):
    return Coalesce(
        Subquery(
            _visible_links(filters)
            .filter(admin=OuterRef("pk"))
            .values("admin")
            .annotate(total=Sum("channel__members"))
            .values("total"),
            output_field=IntegerField(),
        ),
        Value(0),
    )


def _category_exists(category_id: int, filters: AdminFilters):
    links = ChannelCategory.objects.filter(
        Q(channel__channel_admins__admin=OuterRef("pk"))
        & _relation_q(filters, "channel__channel_admins__"),
        category_id=category_id,
        is_excluded=False,
    )
    if filters.category_basis == "main":
        links = links.filter(rank=1)
    if filters.category_strong:
        links = links.filter(level=ChannelCategory.Level.STRONG)
    return Exists(links)


def filtered_admins(filters: AdminFilters):
    """Build the filtered/sorted AdminHandle queryset for list and export."""
    queryset = AdminHandle.objects.all()

    if filters.clean:
        queryset = queryset.exclude(
            Q(is_bot=True) | Q(status=AdminHandle.Status.REJECTED)
        )
    if filters.statuses:
        queryset = queryset.filter(status__in=filters.statuses)
    if filters.platform:
        queryset = queryset.filter(platform=filters.platform)
    if filters.query:
        queryset = queryset.filter(handle__icontains=filters.query.lower())

    visible_links = _visible_links(filters)
    queryset = queryset.annotate(
        _channel_count=_subquery_count(
            visible_links.filter(admin=OuterRef("pk"))
        ),
        _category_count=_category_count_subquery(filters),
        _members_total=_members_subquery(filters),
        _shop_count=_subquery_count(
            visible_links.filter(
                admin=OuterRef("pk"), channel__is_shop=True
            )
        ),
        _nonshop_count=_subquery_count(
            visible_links.filter(
                admin=OuterRef("pk"), channel__is_shop=False
            )
        ),
    )

    if filters.source != "all" or not filters.show_unlikely:
        queryset = queryset.filter(_channel_count__gt=0)
    queryset = queryset.filter(_channel_count__gte=filters.min_channels)
    if filters.category_min is not None:
        queryset = queryset.filter(_category_count__gte=filters.category_min)
    for category_id in filters.categories:
        queryset = queryset.filter(_category_exists(category_id, filters))
    if filters.shop_both:
        queryset = queryset.filter(_shop_count__gt=0, _nonshop_count__gt=0)

    return _sort_queryset(queryset, filters)


def shared_admin_count(filters: AdminFilters | None = None) -> int:
    """Count admins that appear in at least two channels.

    The visibility rules (source, confidence, clean, status, platform and
    search query) follow the admin list so the banner describes the same
    cohort the user is looking at, but it ignores the min-channels threshold
    and diversity/category filters.
    """
    filters = filters or AdminFilters()
    queryset = AdminHandle.objects.all()
    if filters.clean:
        queryset = queryset.exclude(
            Q(is_bot=True) | Q(status=AdminHandle.Status.REJECTED)
        )
    if filters.statuses:
        queryset = queryset.filter(status__in=filters.statuses)
    if filters.platform:
        queryset = queryset.filter(platform=filters.platform)
    if filters.query:
        queryset = queryset.filter(handle__icontains=filters.query.lower())
    visible_links = _visible_links(filters)
    shared_count = _subquery_count(
        visible_links.filter(admin=OuterRef("pk"))
    )
    queryset = queryset.annotate(_shared_channel_count=shared_count)
    if filters.source != "all" or not filters.show_unlikely:
        queryset = queryset.filter(_shared_channel_count__gt=0)
    return queryset.filter(_shared_channel_count__gte=2).count()


def _sort_queryset(queryset, filters: AdminFilters):
    field = filters.sort
    descending = filters.direction == "desc"
    if field == "handle":
        ordering = F("handle").desc() if descending else F("handle").asc()
    elif field == "status":
        ordering = F("status").desc() if descending else F("status").asc()
    elif field == "platform":
        ordering = F("platform").desc() if descending else F("platform").asc()
    else:
        annotation = {
            "channel_count": "_channel_count",
            "category_count": "_category_count",
            "members_total": "_members_total",
            "shop_count": "_shop_count",
        }[field]
        ordering = (
            F(annotation).desc(nulls_last=True)
            if descending
            else F(annotation).asc(nulls_last=True)
        )
    return queryset.order_by(ordering, "handle", "id")


@dataclass
class AdminQueryResult:
    rows: list[dict]
    total: int
    page: int
    per_page: int
    pages: int
    filters: dict

    def to_dict(self) -> dict:
        return {
            "rows": self.rows,
            "total": self.total,
            "page": self.page,
            "per_page": self.per_page,
            "pages": self.pages,
            "filters": self.filters,
        }


_CONFIDENCE_ORDER = {
    ChannelAdmin.Confidence.UNLIKELY: 0,
    ChannelAdmin.Confidence.SUSPECTED: 1,
    ChannelAdmin.Confidence.LIKELY: 2,
}


def _admin_metadata(admin_ids: list[int], filters: AdminFilters) -> dict:
    """Main categories and strongest confidence for the current page."""
    result = {
        admin_id: {"main_categories": [], "confidence": ""}
        for admin_id in admin_ids
    }
    if not admin_ids:
        return result
    links = _visible_links(filters).filter(
        admin_id__in=admin_ids
    ).values_list("admin_id", "channel_id", "confidence")
    channel_to_admins: dict[int, list[int]] = {}
    for admin_id, channel_id, confidence in links:
        entry = result[admin_id]
        if (
            not entry["confidence"]
            or _CONFIDENCE_ORDER.get(confidence, 0)
            > _CONFIDENCE_ORDER.get(entry["confidence"], -1)
        ):
            entry["confidence"] = confidence
        channel_to_admins.setdefault(channel_id, []).append(admin_id)

    if channel_to_admins:
        main_links = (
            ChannelCategory.objects.filter(
                channel_id__in=list(channel_to_admins),
                rank=1,
                is_excluded=False,
            )
            .select_related("category")
            .order_by("category__name")
        )
        names: dict[int, set[str]] = {}
        for link in main_links:
            for admin_id in channel_to_admins.get(link.channel_id, []):
                names.setdefault(admin_id, set()).add(link.category.name)
        for admin_id, values in names.items():
            result[admin_id]["main_categories"] = sorted(values)
    return result


def serialize_admin(admin: AdminHandle) -> dict:
    return {
        "id": admin.pk,
        "handle": admin.handle,
        "platform": admin.platform,
        "platform_label": admin.get_platform_display(),
        "status": admin.status,
        "status_label": admin.get_status_display(),
        "is_bot": admin.is_bot,
        "channel_count": getattr(admin, "_channel_count", 0) or 0,
        "category_count": getattr(admin, "_category_count", 0) or 0,
        "members_total": getattr(admin, "_members_total", 0) or 0,
        "shop_count": getattr(admin, "_shop_count", 0) or 0,
        "main_categories": [],
        "confidence": "",
        "confidence_label": "",
        "is_shared": False,
    }


def run_query(filters: AdminFilters) -> AdminQueryResult:
    queryset = filtered_admins(filters)
    total = queryset.count()
    offset = (filters.page - 1) * filters.per_page
    page_admins = list(queryset[offset : offset + filters.per_page])
    metadata = _admin_metadata([admin.pk for admin in page_admins], filters)
    confidence_labels = dict(ChannelAdmin.Confidence.choices)
    rows = []
    for admin in page_admins:
        row = serialize_admin(admin)
        meta = metadata.get(admin.pk, {})
        row["main_categories"] = meta.get("main_categories", [])
        row["confidence"] = meta.get("confidence", "")
        row["confidence_label"] = confidence_labels.get(row["confidence"], "")
        row["is_shared"] = row["channel_count"] > filters.shared_threshold
        rows.append(row)
    pages = max(1, math.ceil(total / filters.per_page) if filters.per_page else 0)
    return AdminQueryResult(
        rows=rows,
        total=total,
        page=filters.page,
        per_page=filters.per_page,
        pages=pages,
        filters=filters.to_dict(),
    )
