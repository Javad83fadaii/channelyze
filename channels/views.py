"""Views for the channel list, search, saved filters and exports."""

from __future__ import annotations

from urllib.parse import parse_qs, urlencode

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.http import FileResponse, Http404, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from admins.services import set_channel_admin_status
from categories.manual import apply_manual_change
from categories.models import Category, ChannelCategory
from categories.versions import needs_recategorization

from .admin_extraction import normalize_handle
from .availability import channel_data_availability
from .export_jobs import get_job, job_path, start_export
from .exports import csv_response, excel_response
from .filters import (
    PER_PAGE_CHOICES,
    filtered_channels,
    parse_filters,
    run_query,
    view_null_reason,
)
from .models import AdminHandle, Channel, ChannelAdmin, Post, SavedFilter

NAV = "channels"
PAGE_TITLE = "کانال‌ها"
PAGE_SUBTITLE = "فیلتر، جستجو و خروجی کانال‌ها"


def _filters_from_query(query: str) -> dict:
    parsed = parse_qs((query or "").lstrip("?"), keep_blank_values=False)
    return {
        key: values if len(values) > 1 else values[0]
        for key, values in parsed.items()
    }


def _query_from_filters(data) -> str:
    if isinstance(data, str):
        return data.lstrip("?")
    if not isinstance(data, dict):
        return ""
    pairs: list[tuple[str, str]] = []
    for key, value in data.items():
        if isinstance(value, (list, tuple)):
            pairs.extend((key, str(item)) for item in value)
        elif value is not None:
            pairs.append((key, str(value)))
    return urlencode(pairs)


def _saved_filters():
    return [
        {
            "id": saved.pk,
            "name": saved.name,
            "query": _query_from_filters(saved.filters),
        }
        for saved in SavedFilter.objects.order_by("name", "id")
    ]


def channel_list(request):
    filters = parse_filters(request.GET)
    result = run_query(filters)
    availability = channel_data_availability()
    column_count = 5 + sum(
        1
        for key in ("view_percent", "status", "bio")
        if availability.get(f"has_{key}")
    )
    more_filters_open = bool(
        filters.admin_query
        or filters.shared_admin
        or filters.statuses
        or filters.view_null != "auto"
        or filters.level != "both"
        or filters.category_logic != "and"
        or filters.category_exact
        or filters.main_only
        or filters.category_min is not None
        or filters.category_max is not None
        or filters.uncategorized
        or filters.sort != "members"
        or filters.direction != "desc"
        or filters.per_page != 50
        or filters.search_mode != "all"
    )
    return render(
        request,
        "channels/list.html",
        {
            "page_title": PAGE_TITLE,
            "page_subtitle": PAGE_SUBTITLE,
            "active_nav": NAV,
            "result": result,
            "filters": filters,
            "saved_filters": _saved_filters(),
            "categories": Category.objects.order_by("name"),
            "status_choices": Channel.Status.choices,
            "per_page_choices": PER_PAGE_CHOICES,
            "keywords_dirty": needs_recategorization(),
            "list_query": request.GET.urlencode(),
            "data_url": reverse("channels:data"),
            "availability": availability,
            "column_count": column_count,
            "more_filters_open": more_filters_open,
            "channel_config": {
                "dataUrl": reverse("channels:data"),
                "csvUrl": reverse("channels:export", args=["csv"]),
                "excelUrl": reverse("channels:export", args=["xlsx"]),
                "detailUrlTemplate": reverse(
                    "channels:detail", args=["__CHANNEL_ID__"]
                ),
                "filters": filters.to_dict(),
                "availability": availability,
                "exportThreshold": settings.EXPORT_ASYNC_THRESHOLD,
                "exportJobUrl": reverse("channels:export_job_start"),
                "csrfToken": get_token(request),
            },
        },
    )


@require_GET
def channel_data(request):
    result = run_query(parse_filters(request.GET))
    return JsonResponse(result.to_dict())


def _get_channel(channel_id: str) -> Channel:
    channel = Channel.objects.filter(channel_id=channel_id).first()
    if channel is None and channel_id.isdigit():
        channel = Channel.objects.filter(pk=int(channel_id)).first()
    if channel is None:
        raise Http404("کانال پیدا نشد.")
    return channel


def _page_neighbours(channel: Channel, filters):
    """Return the previous and next channel of the current filtered page."""

    offset = (filters.page - 1) * filters.per_page
    ids = list(
        filtered_channels(filters).values_list("channel_id", flat=True)[
            offset : offset + filters.per_page
        ]
    )
    try:
        index = ids.index(channel.channel_id)
    except ValueError:
        return None, None
    wanted = []
    if index > 0:
        wanted.append(ids[index - 1])
    if index < len(ids) - 1:
        wanted.append(ids[index + 1])
    by_id = {
        item.channel_id: item
        for item in Channel.objects.filter(channel_id__in=wanted)
    }
    previous = by_id.get(ids[index - 1]) if index > 0 else None
    following = by_id.get(ids[index + 1]) if index < len(ids) - 1 else None
    return previous, following


def _detail_categories(channel: Channel) -> dict:
    links = list(
        channel.channel_categories.filter(is_excluded=False)
        .select_related("category")
        .order_by("rank", "category__name")
    )
    excluded = list(
        channel.channel_categories.filter(is_excluded=True)
        .select_related("category")
        .order_by("category__name")
    )
    linked_ids = [link.category_id for link in links]
    available = (
        Category.objects.filter(is_active=True)
        .exclude(pk__in=linked_ids)
        .order_by("name")
    )
    return {
        "categories": links,
        "excluded_categories": excluded,
        "available_categories": available,
    }


def _detail_admins(channel: Channel, show_unlikely: bool = False) -> dict:
    admins = list(
        channel.channel_admins.select_related("admin").order_by(
            "admin__handle", "pk"
        )
    )
    if not show_unlikely:
        admins = [
            relation
            for relation in admins
            if relation.confidence != ChannelAdmin.Confidence.UNLIKELY
        ]
    return {"admins": admins, "show_unlikely": show_unlikely}


def _detail_posts(channel: Channel) -> list:
    """All posts as one list: newest first, then by position.

    A post that appears in both the latest and older groups keeps the
    ``in_both`` flag. ``kind_label`` is the small chip text.
    """
    posts = list(channel.posts.all())
    latest_ids = {post.post_id for post in posts if post.kind == Post.Kind.LATEST}
    older_ids = {post.post_id for post in posts if post.kind == Post.Kind.OLDER}
    both = latest_ids & older_ids
    members = channel.members or 0
    labels = {
        Post.Kind.LATEST: "آخر",
        Post.Kind.OLDER: "قدیمی‌تر",
        Post.Kind.OTHER: "دیگر",
    }
    for post in posts:
        post.in_both = post.post_id in both
        post.view_ratio = (
            round(post.views * 100.0 / members, 1) if members else None
        )
        post.kind_label = labels.get(post.kind, "دیگر")

    def sort_key(post):
        if post.published_at is not None:
            return (0, -post.published_at.timestamp(), post.position or 0, post.pk)
        return (1, 0.0, post.position or 0, post.pk)

    posts.sort(key=sort_key)
    return posts


@require_GET
def channel_detail(request, channel_id: str):
    channel = _get_channel(channel_id)
    filters = parse_filters(request.GET)
    previous, following = _page_neighbours(channel, filters)
    posts = _detail_posts(channel)
    list_query = request.GET.urlencode()
    context = {
        "page_title": channel.name or channel.channel_id,
        "page_subtitle": "جزئیات کانال، پست‌ها و دسته‌بندی دستی",
        "active_nav": NAV,
        "channel": channel,
        "posts": posts,
        "post_count": len(posts),
        "visible_posts": posts[:2],
        "hidden_posts": posts[2:],
        "has_more_posts": len(posts) > 2,
        "view_reason": view_null_reason(channel),
        "previous_channel": previous,
        "next_channel": following,
        "list_query": list_query,
        "back_url": reverse("channels:list")
        + (("?" + list_query) if list_query else ""),
        "detail_config": {
            "csrfToken": get_token(request),
        },
    }
    context.update(_detail_categories(channel))
    context.update(
        _detail_admins(
            channel,
            show_unlikely=(request.GET.get("show_unlikely") or "")
            in {"1", "on", "true", "yes"},
        )
    )
    return render(request, "channels/detail.html", context)


# --- Manual category editing (stage 7) --------------------------------------


def _wants_json(request) -> bool:
    return request.headers.get("x-requested-with") == "XMLHttpRequest"


def _detail_url(channel: Channel, query: str = "") -> str:
    url = reverse("channels:detail", args=[channel.channel_id])
    return url + (("?" + query) if query else "")


def _category_payload(request, channel: Channel, message: str, status: int = 200):
    if not _wants_json(request):
        if status >= 400:
            messages.error(request, message)
        else:
            messages.success(request, message)
        return redirect(_detail_url(channel, request.GET.urlencode()))

    links = _detail_categories(channel)
    html = render_to_string(
        "channels/_detail_categories.html",
        {
            "channel": channel,
            "list_query": request.GET.urlencode(),
            **links,
        },
        request=request,
    )
    return JsonResponse(
        {
            "ok": status < 400,
            "message": message,
            "html": html,
            "is_shop": channel.is_shop,
            "main_category": next(
                (
                    link.category.name
                    for link in links["categories"]
                    if link.rank == 1
                ),
                "",
            ),
        },
        status=status,
    )


@require_POST
def channel_category_add(request, channel_id: str):
    channel = _get_channel(channel_id)
    raw_id = request.POST.get("category_id") or request.POST.get("category")
    category = Category.objects.filter(pk=raw_id).first() if raw_id else None
    if category is None:
        return _category_payload(
            request, channel, "دسته انتخاب‌شده پیدا نشد.", status=400
        )

    link = ChannelCategory.objects.filter(
        channel=channel, category=category
    ).first()
    if link is not None and not link.is_excluded:
        return _category_payload(
            request, channel, "این دسته قبلاً برای این کانال ثبت شده است.", status=400
        )
    with transaction.atomic():
        if link is not None:
            link.is_excluded = False
            link.source_type = ChannelCategory.SourceType.MANUAL
            link.rank = 0
            link.save(update_fields=["is_excluded", "source_type", "rank"])
            message = "دسته بازگردانی شد."
        else:
            ChannelCategory.objects.create(
                channel=channel,
                category=category,
                score=0,
                source=ChannelCategory.Source.NAME,
                source_type=ChannelCategory.SourceType.MANUAL,
                matched_keywords=[],
                rank=0,
                level=ChannelCategory.Level.STRONG,
            )
            message = "دسته به‌صورت دستی اضافه شد."

        apply_manual_change(channel)
    channel.refresh_from_db()
    return _category_payload(request, channel, message)


@require_POST
def channel_category_remove(request, channel_id: str, pk: int):
    channel = _get_channel(channel_id)
    link = get_object_or_404(ChannelCategory, channel=channel, pk=pk)
    with transaction.atomic():
        if link.source_type == ChannelCategory.SourceType.AUTO:
            link.source_type = ChannelCategory.SourceType.MANUAL
            link.is_excluded = True
            link.rank = 0
            link.save(update_fields=["source_type", "is_excluded", "rank"])
            message = (
                "دسته خودکار حذف شد؛ تا دسته‌بندی مجدد دوباره اضافه نمی‌شود."
            )
        else:
            link.delete()
            message = "دسته دستی حذف شد."
        apply_manual_change(channel)
    channel.refresh_from_db()
    return _category_payload(request, channel, message)


@require_POST
def channel_category_restore(request, channel_id: str, pk: int):
    channel = _get_channel(channel_id)
    link = get_object_or_404(
        ChannelCategory, channel=channel, pk=pk, is_excluded=True
    )
    with transaction.atomic():
        link.is_excluded = False
        link.source_type = ChannelCategory.SourceType.MANUAL
        link.rank = 0
        link.save(update_fields=["is_excluded", "source_type", "rank"])
        apply_manual_change(channel)
    channel.refresh_from_db()
    return _category_payload(request, channel, "دسته بازگردانی شد.")


@require_POST
def channel_category_primary(request, channel_id: str, pk: int):
    channel = _get_channel(channel_id)
    link = get_object_or_404(
        ChannelCategory, channel=channel, pk=pk, is_excluded=False
    )
    with transaction.atomic():
        if link.source_type == ChannelCategory.SourceType.AUTO:
            link.source_type = ChannelCategory.SourceType.MANUAL
        link.rank = 1
        link.save(update_fields=["source_type", "rank"])
        apply_manual_change(channel, primary_link=link)
    channel.refresh_from_db()
    return _category_payload(
        request, channel, "این دسته به‌عنوان دسته اصلی تعیین شد."
    )


# --- Admin handles on a channel (stage 10) ----------------------------------


@require_POST
def channel_admin_add(request, channel_id: str):
    channel = _get_channel(channel_id)
    handle = normalize_handle(request.POST.get("handle"))
    platform = (request.POST.get("platform") or "").strip()
    if handle is None:
        messages.error(
            request,
            "آیدی معتبر نیست؛ ۴ تا ۳۲ نویسه، شروع با حرف و فقط حروف/عدد/زیرخط.",
        )
    elif platform not in AdminHandle.Platform.values:
        messages.error(request, "پلتفرم انتخاب‌شده معتبر نیست.")
    else:
        admin, _created = AdminHandle.objects.get_or_create(
            platform=platform,
            handle=handle,
            defaults={"is_bot": handle.endswith("bot")},
        )
        relation, created = ChannelAdmin.objects.get_or_create(
            channel=channel,
            admin=admin,
            defaults={
                "platform": platform,
                "source": ChannelAdmin.Source.MANUAL,
                "confidence": ChannelAdmin.Confidence.LIKELY,
                "status": ChannelAdmin.Status.CONFIRMED,
                "context": "افزودن دستی",
            },
        )
        if not created:
            relation.platform = platform
            relation.source = ChannelAdmin.Source.MANUAL
            relation.confidence = ChannelAdmin.Confidence.LIKELY
            relation.status = ChannelAdmin.Status.CONFIRMED
            relation.context = relation.context or "افزودن دستی"
            relation.save(
                update_fields=[
                    "platform",
                    "source",
                    "confidence",
                    "status",
                    "context",
                ]
            )
        if admin.status != AdminHandle.Status.CONFIRMED:
            admin.status = AdminHandle.Status.CONFIRMED
            admin.save(update_fields=["status"])
        messages.success(request, "ادمین به کانال اضافه شد.")
    query = request.GET.urlencode()
    target = reverse("channels:detail", args=[channel.channel_id])
    return redirect(target + (("?" + query) if query else ""))


@require_POST
def channel_admin_status(request, channel_id: str, pk: int):
    channel = _get_channel(channel_id)
    relation = get_object_or_404(ChannelAdmin, channel=channel, pk=pk)
    status = (request.POST.get("status") or "").strip()
    if status not in {
        ChannelAdmin.Status.CONFIRMED,
        ChannelAdmin.Status.REJECTED,
        ChannelAdmin.Status.SUSPECTED,
    }:
        messages.error(request, "وضعیت انتخاب‌شده معتبر نیست.")
    else:
        set_channel_admin_status(relation, status)
        messages.success(request, "وضعیت ادمین به‌روز شد.")
    query = request.GET.urlencode()
    target = reverse("channels:detail", args=[channel.channel_id])
    return redirect(target + (("?" + query) if query else ""))


@require_POST
def save_filter(request):
    name = (request.POST.get("name") or "").strip()
    query = (request.POST.get("query") or "").strip()
    if not name:
        messages.error(request, "برای ذخیره فیلتر یک نام وارد کنید.")
    else:
        SavedFilter.objects.create(
            name=name[:120], filters=_filters_from_query(query)
        )
        messages.success(request, "فیلتر ذخیره شد.")
    target = "/channels/"
    if query:
        target += "?" + query.lstrip("?")
    return redirect(target)


@require_POST
def delete_filter(request, pk: int):
    saved = get_object_or_404(SavedFilter, pk=pk)
    saved.delete()
    messages.success(request, "فیلتر ذخیره‌شده حذف شد.")
    return redirect("channels:list")


@require_GET
def export_channels(request, fmt: str):
    filters = parse_filters(request.GET)
    queryset = filtered_channels(filters)
    if fmt == "csv":
        response = csv_response(queryset)
    elif fmt in {"xlsx", "excel"}:
        response = excel_response(queryset)
    else:
        raise Http404("قالب خروجی ناشناخته است.")
    try:
        response["X-Total-Rows"] = str(queryset.count())
    except Exception:
        pass
    return response


@require_POST
def export_job_start(request):
    fmt = (request.POST.get("fmt") or "xlsx").strip().lower()
    if fmt not in {"csv", "xlsx", "excel"}:
        raise Http404("قالب خروجی ناشناخته است.")
    fmt = "xlsx" if fmt in {"xlsx", "excel"} else "csv"
    query = request.POST.get("query") or ""
    filters = parse_filters(_filters_from_query(query))
    queryset = filtered_channels(filters)
    total = queryset.count()
    token = start_export(fmt, filters, total)
    return JsonResponse(
        {
            "ok": True,
            "token": token,
            "status_url": reverse("channels:export_job_status", args=[token]),
            "download_url": reverse(
                "channels:export_job_download", args=[token]
            ),
            "total": total,
        }
    )


@require_GET
def export_job_status(request, token: str):
    job = get_job(token)
    if job is None:
        return JsonResponse(
            {"ok": False, "message": "خروجی پیدا نشد یا منقضی شده است."},
            status=404,
        )
    return JsonResponse({"ok": True, "job": job})


@require_GET
def export_job_download(request, token: str):
    job = get_job(token)
    path = job_path(token)
    if job is None or path is None or job["status"] != "done":
        raise Http404("فایل خروجی آماده نیست.")
    content_type = (
        "text/csv; charset=utf-8"
        if job["format"] == "csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return FileResponse(
        open(path, "rb"),
        as_attachment=True,
        filename=job["filename"],
        content_type=content_type,
    )
