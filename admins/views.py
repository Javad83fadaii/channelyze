"""Views for the admin list, admin detail and extraction job."""

from __future__ import annotations

from django.conf import settings
from django.contrib import messages
from django.http import Http404, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from categories.models import Category
from channels.admin_extraction import load_blocklist_matcher
from channels.filters import categories_for_channels
from channels.models import AdminBlocklist, AdminHandle, ChannelAdmin

from .exports import csv_response, excel_response
from .filters import (
    PER_PAGE_CHOICES,
    PLATFORM_VALUES,
    SOURCE_VALUES,
    STATUS_VALUES,
    parse_filters,
    run_query,
    shared_admin_count,
)
from .jobs import get_job, start_extraction
from .services import set_admin_status, set_channel_admin_status

NAV = "admins"
PAGE_TITLE = "ادمین‌ها"
PAGE_SUBTITLE = "آیدی‌های استخراج‌شده، ادمین‌های مشترک و مدیریت تأیید"


def _status_choices():
    return [
        (value, label)
        for value, label in AdminHandle.Status.choices
        if value in STATUS_VALUES
    ]


def _platform_choices():
    return [
        (value, label)
        for value, label in AdminHandle.Platform.choices
        if value in PLATFORM_VALUES
    ]


def _source_choices():
    labels = {
        "bio": "فقط بیو (و افزودن دستی)",
        "posts": "فقط پست‌ها",
        "all": "هر دو",
    }
    return [(value, labels[value]) for value in SOURCE_VALUES]


def admin_list(request):
    filters = parse_filters(request.GET)
    result = run_query(filters)
    return render(
        request,
        "admins/list.html",
        {
            "page_title": PAGE_TITLE,
            "page_subtitle": PAGE_SUBTITLE,
            "active_nav": NAV,
            "result": result,
            "filters": filters,
            "shared_admin_count": shared_admin_count(filters),
            "categories": Category.objects.order_by("name"),
            "status_choices": _status_choices(),
            "platform_choices": _platform_choices(),
            "source_choices": _source_choices(),
            "per_page_choices": PER_PAGE_CHOICES,
            "blocklist_count": AdminBlocklist.objects.count(),
            "list_query": request.GET.urlencode(),
            "admin_config": {
                "extractUrl": reverse("admins:extract_start"),
                "statusUrlTemplate": reverse(
                    "admins:extract_status", args=["__TOKEN__"]
                ),
                "csrfToken": get_token(request),
            },
        },
    )


def _channel_rows(admin: AdminHandle, show_unlikely: bool = False):
    relations = list(
        admin.channel_links.select_related("channel").order_by(
            "channel__channel_id"
        )
    )
    if not show_unlikely:
        relations = [
            relation
            for relation in relations
            if relation.confidence
            != ChannelAdmin.Confidence.UNLIKELY
        ]
    category_map = categories_for_channels(
        relation.channel_id for relation in relations
    )
    rows = []
    for relation in relations:
        categories = category_map.get(relation.channel_id, [])
        main = next(
            (item for item in categories if item.get("is_main")),
            categories[0] if categories else None,
        )
        others = [
            item
            for item in categories
            if main is None or item.get("id") != main.get("id")
        ]
        rows.append(
            {
                "relation": relation,
                "channel": relation.channel,
                "categories": categories,
                "main": main,
                "others": others,
            }
        )
    return relations, rows


def admin_detail(request, pk: int):
    admin = get_object_or_404(AdminHandle, pk=pk)
    show_unlikely = (request.GET.get("show_unlikely") or "") in {
        "1",
        "on",
        "true",
        "yes",
    }
    relations, rows = _channel_rows(admin, show_unlikely)
    category_ids = {
        item["id"] for row in rows for item in row["categories"]
    }
    members = sum(
        relation.channel.members or 0 for relation in relations
    )
    shared_threshold = int(
        getattr(settings, "ADMIN_SHARED_ACCOUNT_THRESHOLD", 50)
    )
    return render(
        request,
        "admins/detail.html",
        {
            "page_title": f"ادمین {admin.handle}",
            "page_subtitle": admin.get_platform_display(),
            "active_nav": NAV,
            "admin": admin,
            "rows": rows,
            "channel_count": len(relations),
            "category_count": len(category_ids),
            "members_total": members,
            "shop_count": sum(
                1 for relation in relations if relation.channel.is_shop
            ),
            "show_unlikely": show_unlikely,
            "shared_threshold": shared_threshold,
            "is_shared": len(relations) > shared_threshold,
            "status_choices": _status_choices(),
            "blocklist_count": AdminBlocklist.objects.count(),
        },
    )


@require_POST
def admin_status(request, pk: int):
    admin = get_object_or_404(AdminHandle, pk=pk)
    status = (request.POST.get("status") or "").strip()
    if status not in {
        AdminHandle.Status.CONFIRMED,
        AdminHandle.Status.REJECTED,
        AdminHandle.Status.SUSPECTED,
    }:
        messages.error(request, "وضعیت انتخاب‌شده معتبر نیست.")
    else:
        set_admin_status(admin, status)
        messages.success(request, "وضعیت ادمین برای همه کانال‌ها به‌روز شد.")
    return redirect("admins:detail", pk=admin.pk)


@require_POST
def channel_status(request, pk: int, channel_id: str):
    admin = get_object_or_404(AdminHandle, pk=pk)
    relation = get_object_or_404(
        ChannelAdmin, admin=admin, channel__channel_id=channel_id
    )
    status = (request.POST.get("status") or "").strip()
    if status not in {
        ChannelAdmin.Status.CONFIRMED,
        ChannelAdmin.Status.REJECTED,
        ChannelAdmin.Status.SUSPECTED,
    }:
        messages.error(request, "وضعیت انتخاب‌شده معتبر نیست.")
    else:
        set_channel_admin_status(relation, status)
        messages.success(request, "وضعیت این کانال به‌روز شد.")
    return redirect("admins:detail", pk=admin.pk)


@require_POST
def admin_not_admin(request, pk: int):
    """Reject every relation of an admin and optionally blocklist it."""
    admin = get_object_or_404(AdminHandle, pk=pk)
    set_admin_status(admin, AdminHandle.Status.REJECTED)
    if (request.POST.get("add_blocklist") or "") in {
        "1",
        "on",
        "true",
        "yes",
    }:
        AdminBlocklist.objects.get_or_create(
            pattern=admin.handle.lower(),
            match_type=AdminBlocklist.MatchType.EXACT,
            defaults={"description": "رد از صفحه ادمین"},
        )
    messages.success(request, "این آیدی برای همه کانال‌ها رد شد.")
    return redirect("admins:detail", pk=admin.pk)


def _normalize_blocklist_pattern(value: str | None) -> str:
    return (value or "").strip().lstrip("@").lower()


def blocklist_list(request):
    entries = AdminBlocklist.objects.order_by("pattern", "match_type")
    return render(
        request,
        "admins/blocklist.html",
        {
            "page_title": "فهرست مسدود",
            "page_subtitle": "آیدی‌هایی که هرگز نباید به‌عنوان ادمین تحلیل شوند",
            "active_nav": NAV,
            "entries": entries,
        },
    )


@require_POST
def blocklist_add(request):
    pattern = _normalize_blocklist_pattern(request.POST.get("pattern"))
    match_type = (request.POST.get("match_type") or "").strip()
    description = (request.POST.get("description") or "").strip()
    if not pattern:
        messages.error(request, "الگو خالی است.")
    elif match_type not in AdminBlocklist.MatchType.values:
        messages.error(request, "نوع تطبیق معتبر نیست.")
    elif len(pattern) > 64:
        messages.error(request, "الگو حداکثر ۶۴ نویسه است.")
    else:
        _, created = AdminBlocklist.objects.get_or_create(
            pattern=pattern,
            match_type=match_type,
            defaults={"description": description},
        )
        if created:
            messages.success(request, "الگو به فهرست مسدود اضافه شد.")
        else:
            messages.info(request, "این الگو از قبل در فهرست مسدود است.")
    return redirect("admins:blocklist")


@require_POST
def blocklist_delete(request, pk: int):
    entry = get_object_or_404(AdminBlocklist, pk=pk)
    entry.delete()
    messages.success(request, "الگو از فهرست مسدود حذف شد.")
    return redirect("admins:blocklist")


@require_POST
def blocklist_apply(request):
    matcher = load_blocklist_matcher()
    if matcher.is_empty:
        messages.info(request, "فهرست مسدود خالی است.")
        return redirect("admins:blocklist")
    admins = AdminHandle.objects.filter(matcher.as_q())
    count = admins.count()
    admins.update(status=AdminHandle.Status.REJECTED)
    ChannelAdmin.objects.filter(admin__in=admins).update(
        status=ChannelAdmin.Status.REJECTED
    )
    messages.success(
        request, f"{count} آیدی منطبق با فهرست مسدود، رد شد."
    )
    return redirect("admins:blocklist")


@require_POST
def extract_start(request):
    scan_posts = (request.POST.get("scan_posts") or "") in {
        "1",
        "on",
        "true",
        "yes",
    }
    token = start_extraction(scan_posts)
    return JsonResponse(
        {
            "ok": True,
            "token": token,
            "status_url": reverse("admins:extract_status", args=[token]),
        }
    )


@require_GET
def extract_status(request, token: str):
    job = get_job(token)
    if job is None:
        return JsonResponse(
            {"ok": False, "message": "کار استخراج پیدا نشد یا منقضی شده است."},
            status=404,
        )
    return JsonResponse({"ok": True, "job": job})


@require_GET
def export_admins(request, fmt: str):
    filters = parse_filters(request.GET)
    if fmt == "csv":
        return csv_response(filters)
    if fmt in {"xlsx", "excel"}:
        return excel_response(filters)
    raise Http404("قالب خروجی ناشناخته است.")
