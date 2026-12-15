"""Views for categories, keywords, settings and automatic categorization."""

from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from channels.models import Channel
from core.text import normalize_fa

from .engine import category_counts, preview_categorization, refresh_is_shop
from .forms import (
    CategorizationSettingsForm,
    CategoryForm,
    ExclusionForm,
    KeywordForm,
)
from .jobs import running_job, start_job
from .keyword_backup import backup_keywords
from .keyword_export import excel_response as keyword_excel_response
from .keyword_import import KeywordImportError, import_keywords
from .models import (
    CategorizationJob,
    CategorizationSettings,
    Category,
    ChannelCategory,
    Keyword,
)
from .scoring import (
    STRENGTH_ALIASES,
    STRENGTH_LABELS,
    STRENGTH_SCORES,
    keyword_type,
    keyword_type_label,
    scores_for_strength,
)
from .versions import (
    bump_keywords_version,
    mark_categorized,
    needs_recategorization,
    suspend_version_bumps,
    version_state,
)

NAV = "categories"
PAGE_TITLE = "دسته‌ها و کلیدواژه‌ها"
WORKSPACE_TYPES = ("strong", "weak", "penalty", "custom")


# --- Categories -------------------------------------------------------------


def category_list(request):
    """Compatibility URL: the old category page is merged into the workspace."""
    return keyword_workspace(request)


@require_POST
def category_add(request):
    form = CategoryForm(request.POST)
    if form.is_valid():
        category = form.save(commit=False)
        category.group = (request.POST.get("group") or "").strip()[:120]
        category.save()
        messages.success(request, "دسته ساخته شد.")
    else:
        messages.error(request, _form_errors(form))
    return redirect("categories:list")


def category_edit(request, pk: int):
    category = get_object_or_404(Category, pk=pk)
    if request.method == "POST":
        was_commercial = category.is_commercial
        form = CategoryForm(request.POST, instance=category)
        if form.is_valid():
            category = form.save()
            if category.is_commercial != was_commercial:
                refresh_is_shop()
            messages.success(request, "دسته ویرایش شد.")
            return redirect("categories:list")
        messages.error(request, _form_errors(form))
    else:
        form = CategoryForm(instance=category)
    return render(
        request,
        "categories/category_form.html",
        {
            "page_title": f"ویرایش {category.name}",
            "page_subtitle": "نام، رنگ، تجاری‌بودن و فعال‌بودن دسته",
            "active_nav": NAV,
            "form": form,
            "category": category,
        },
    )


def category_delete(request, pk: int):
    category = get_object_or_404(Category, pk=pk)
    if request.method == "POST":
        had_keywords = category.keywords.exists()
        with suspend_version_bumps():
            category.delete()
        if had_keywords:
            bump_keywords_version()
        refresh_is_shop()
        messages.success(request, "دسته و کلیدواژه‌های آن حذف شد.")
        return redirect("categories:list")
    return render(
        request,
        "categories/confirm_delete.html",
        {
            "page_title": f"حذف {category.name}",
            "page_subtitle": "این کار قابل بازگشت نیست",
            "active_nav": NAV,
            "object": category,
            "keyword_count": category.keywords.count(),
            "channel_count": category.channel_categories.filter(
                is_excluded=False
            ).count(),
            "cancel_url": "categories:list",
        },
    )


@require_POST
def category_toggle(request, pk: int):
    category = get_object_or_404(Category, pk=pk)
    category.is_active = not category.is_active
    category.save(update_fields=["is_active"])
    messages.success(
        request,
        "دسته فعال شد." if category.is_active else "دسته غیرفعال شد.",
    )
    return redirect("categories:list")


# --- Settings ---------------------------------------------------------------


def settings_edit(request):
    if request.method != "POST":
        return redirect(f"{reverse('categories:workspace')}?panel=settings")
    instance = CategorizationSettings.load()
    form = CategorizationSettingsForm(request.POST, instance=instance)
    if form.is_valid():
        form.save()
        messages.success(request, "تنظیمات دسته‌بندی ذخیره شد.")
    else:
        messages.error(request, _form_errors(form))
    return redirect("categories:list")


def preview_view(request):
    """Preview categorization in memory; only an explicit save persists."""
    saved = CategorizationSettings.current()
    unsaved = False
    if request.method == "POST":
        form = CategorizationSettingsForm(request.POST, instance=saved)
        if form.is_valid():
            settings_obj = form.save(commit=False)
            unsaved = True
        else:
            messages.error(request, _form_errors(form))
            saved = CategorizationSettings.current()
            form = CategorizationSettingsForm(instance=saved)
            settings_obj = saved
    else:
        form = CategorizationSettingsForm(instance=saved)
        settings_obj = saved

    raw_size = request.POST.get("sample_size") if request.method == "POST" else request.GET.get("sample_size")
    sample_size = _parse_sample_size(raw_size)
    preview = preview_categorization(
        sample_size=sample_size,
        settings=settings_obj,
    )
    context = {
        "settings_form": form,
        "preview": preview,
        "sample_size": sample_size,
        "unsaved": unsaved,
    }
    if request.GET.get("partial") or request.POST.get("partial"):
        return render(request, "categories/_preview_panel.html", context)
    return render(
        request,
        "categories/workspace.html",
        _workspace_context(
            request,
            open_panel="preview",
            **context,
        ),
    )


# --- Keywords ---------------------------------------------------------------


def keyword_list(request):
    """Compatibility URL: keyword tables now live in the unified workspace."""
    target = reverse("categories:workspace")
    query = request.GET.urlencode()
    if query:
        target = f"{target}?{query}"
    return redirect(target)


@require_POST
def keyword_add(request):
    form = KeywordForm(request.POST)
    if form.is_valid():
        form.save()
        messages.success(request, "کلیدواژه اضافه شد.")
    else:
        messages.error(request, _form_errors(form))
    return redirect(_back_to_keywords(request))


def keyword_edit(request, pk: int):
    keyword = get_object_or_404(Keyword, pk=pk)
    if request.method == "POST":
        form = KeywordForm(request.POST, instance=keyword)
        if form.is_valid():
            form.save()
            messages.success(request, "کلیدواژه ویرایش شد.")
            return redirect(_back_to_keywords(request))
        messages.error(request, _form_errors(form))
    else:
        form = KeywordForm(instance=keyword)
    return render(
        request,
        "categories/keyword_form.html",
        {
            "page_title": f"ویرایش «{keyword.phrase}»",
            "page_subtitle": keyword.category.name,
            "active_nav": NAV,
            "form": form,
            "keyword": keyword,
        },
    )


@require_POST
def keyword_delete(request, pk: int):
    keyword = get_object_or_404(Keyword, pk=pk)
    keyword.delete()
    messages.success(request, "کلیدواژه حذف شد.")
    return redirect(_back_to_keywords(request))


@require_POST
def keyword_toggle(request, pk: int):
    keyword = get_object_or_404(Keyword, pk=pk)
    keyword.is_active = not keyword.is_active
    keyword.save(update_fields=["is_active"])
    messages.success(
        request, "کلیدواژه فعال شد." if keyword.is_active else "کلیدواژه غیرفعال شد."
    )
    return redirect(_back_to_keywords(request))


@require_POST
def keyword_bulk_edit(request):
    ids = [int(value) for value in request.POST.getlist("selected") if value.isdigit()]
    if not ids:
        messages.error(request, "هیچ کلیدواژه‌ای انتخاب نشده است.")
        return redirect(_back_to_keywords(request))
    action = request.POST.get("action") or ""
    queryset = Keyword.objects.filter(pk__in=ids)
    updated = 0
    if action == "deactivate":
        updated = queryset.update(is_active=False)
    elif action == "activate":
        updated = queryset.update(is_active=True)
    elif action == "score_posts":
        try:
            score = float(request.POST.get("score_posts") or "")
        except (TypeError, ValueError):
            messages.error(request, "امتیاز پست معتبر نیست.")
            return redirect(_back_to_keywords(request))
        updated = queryset.update(score_posts=score)
    elif action == "strength":
        strength = request.POST.get("strength") or ""
        if strength not in STRENGTH_ALIASES:
            messages.error(request, "نوع کلیدواژه معتبر نیست.")
            return redirect(_back_to_keywords(request))
        score_name, score_bio, score_posts = scores_for_strength(
            STRENGTH_ALIASES[strength]
        )
        updated = queryset.update(
            score_name=score_name,
            score_bio=score_bio,
            score_posts=score_posts,
            weight=int(round(score_name / 3)),
        )
    elif action == "move":
        category = Category.objects.filter(pk=request.POST.get("category")).first()
        if category is None:
            messages.error(request, "دسته مقصد معتبر نیست.")
            return redirect(_back_to_keywords(request))
        updated = queryset.update(category=category)
    elif action == "delete":
        selected = list(queryset.values_list("pk", flat=True))
        with suspend_version_bumps():
            deleted, _details = Keyword.objects.filter(pk__in=selected).delete()
        updated = len(selected)
        if selected:
            bump_keywords_version()
        messages.success(
            request,
            f"{updated} کلیدواژه حذف شد؛ برای به‌روزشدن تعداد تطبیق، دسته‌بندی مجدد را اجرا کنید.",
        )
        return redirect(_back_to_keywords(request))
    else:
        messages.error(request, "عملیات گروهی ناشناخته است.")
        return redirect(_back_to_keywords(request))
    if updated:
        bump_keywords_version()
    messages.success(
        request,
        f"{updated} کلیدواژه ویرایش شد؛ برای به‌روزشدن تعداد تطبیق، دسته‌بندی مجدد را اجرا کنید.",
    )
    return redirect(_back_to_keywords(request))


MATCH_MODE_ALIASES = {
    "exact": "exact",
    "prefix": "prefix",
    "contains": "contains",
    "دقیق": "exact",
    "پیشوند": "prefix",
    "شامل": "contains",
}


def _bulk_keyword_objects(category, lines, default_strength):
    """Parse «عبارت | ضعیف | دقیق» lines into unsaved Keyword objects."""
    if default_strength not in STRENGTH_ALIASES:
        default_strength = "strong"
    created = duplicates = invalid = 0
    existing = set(
        Keyword.objects.filter(category=category).values_list(
            "phrase_norm", flat=True
        )
    )
    pending = []
    for line in lines:
        raw = line.strip()
        if not raw:
            continue
        parts = [part.strip() for part in raw.split("|")]
        phrase = parts[0]
        if not phrase:
            invalid += 1
            continue
        strength = default_strength
        mode = ""
        valid = True
        for part in parts[1:]:
            if not part:
                continue
            if part in STRENGTH_ALIASES:
                strength = STRENGTH_ALIASES[part]
            elif part in MATCH_MODE_ALIASES:
                mode = MATCH_MODE_ALIASES[part]
            else:
                valid = False
                break
        if not valid:
            invalid += 1
            continue
        score_name, score_bio, score_posts = scores_for_strength(strength)
        norm = normalize_fa(phrase)
        if not norm or norm in existing:
            duplicates += 1
            continue
        existing.add(norm)
        pending.append(
            Keyword(
                category=category,
                phrase=phrase[:255],
                phrase_norm=norm[:255],
                weight=int(round(score_name / 3)),
                score_name=score_name,
                score_bio=score_bio,
                score_posts=score_posts,
                match_mode=mode or _default_mode(phrase),
            )
        )
    return pending, duplicates, invalid


@require_POST
def keyword_bulk_add(request):
    category = Category.objects.filter(pk=request.POST.get("category")).first()
    if category is None:
        messages.error(request, "ابتدا یک دسته معتبر انتخاب کنید.")
        return redirect("categories:keywords")
    pending, duplicates, invalid = _bulk_keyword_objects(
        category,
        (request.POST.get("lines") or "").splitlines(),
        request.POST.get("strength") or "strong",
    )
    created = 0
    if pending:
        Keyword.objects.bulk_create(pending, batch_size=500, ignore_conflicts=True)
        created = len(pending)
        bump_keywords_version()
    messages.success(
        request,
        f"{created} کلیدواژه اضافه شد؛ {duplicates} تکراری رد شد؛ {invalid} خط نامعتبر.",
    )
    return redirect(_back_to_keywords(request))


def keyword_import_view(request):
    back = reverse("categories:workspace")
    if request.method == "POST":
        upload = request.FILES.get("upload_file")
        name = (request.POST.get("file_name") or "").strip()
        mode = (request.POST.get("mode") or "add").strip()
        replace = mode == "replace"
        if replace and request.POST.get("confirm_replace") != "on":
            messages.error(
                request,
                "برای جایگزینی کلیدواژه‌ها باید تأیید کنید که از همه کلیدواژه‌ها نسخه پشتیبان گرفته می‌شود.",
            )
            return redirect("categories:keyword_import")
        source = None
        if upload is not None:
            if not (upload.name or "").lower().endswith((".xlsx", ".xlsm")):
                messages.error(request, "فقط فایل اکسل xlsx قابل ایمپورت است.")
                return redirect("categories:keyword_import")
            upload.seek(0)
            source = upload
        elif name:
            path = (Path(settings.DATA_INPUT_DIR) / name).resolve()
            directory = Path(settings.DATA_INPUT_DIR).resolve()
            if path.parent != directory or not path.is_file():
                messages.error(request, "فایل انتخاب‌شده در data_input پیدا نشد.")
                return redirect("categories:keyword_import")
            source = path
        if source is None:
            messages.error(request, "ابتدا یک فایل اکسل انتخاب یا آپلود کنید.")
            return redirect("categories:keyword_import")

        backup_path = ""
        if replace:
            try:
                backup_path = str(backup_keywords())
            except OSError as exc:
                messages.error(request, f"ساخت نسخه پشتیبان ناموفق بود: {exc}")
                return redirect("categories:keyword_import")
        try:
            report = import_keywords(
                source,
                sheet_name=request.POST.get("sheet") or "",
                replace=replace,
            )
        except KeywordImportError as exc:
            messages.error(request, str(exc))
            return redirect("categories:keyword_import")
        if backup_path:
            report.backup_path = backup_path
        refresh_is_shop()
        request.session["keyword_import_report"] = report.to_dict()
        messages.success(
            request,
            f"ایمپورت انجام شد: {report.created} کلیدواژه جدید، "
            f"{report.duplicates} تکراری، {report.categories_created} دسته جدید.",
        )
        return redirect(back)

    target = reverse("categories:workspace")
    return redirect(f"{target}?panel=import")


# --- Keyword workspace (stage 6b) -----------------------------------------


def _type_q(value: str) -> Q:
    strong = Q(score_name=6, score_bio=4, score_posts=2)
    weak = Q(score_name=3, score_bio=2, score_posts=1)
    penalty = Q(score_name=-6, score_bio=-4, score_posts=0)
    if value == "strong":
        return strong
    if value == "weak":
        return weak
    if value == "penalty":
        return penalty
    return ~(strong | weak | penalty)


def _workspace_filters(request, queryset=None):
    queryset = queryset if queryset is not None else Keyword.objects.all()
    query = (request.GET.get("q") or "").strip()
    type_value = (request.GET.get("type") or "").strip()
    mode = (request.GET.get("mode") or "").strip()
    category_id = (request.GET.get("category") or "").strip()
    inactive = request.GET.get("inactive") in {"1", "on", "true"}
    frequent = request.GET.get("frequent") in {"1", "on", "true"}

    if category_id.isdigit():
        queryset = queryset.filter(category_id=int(category_id))
    if query:
        normalized = normalize_fa(query)
        queryset = queryset.filter(
            Q(phrase__icontains=query) | Q(phrase_norm__icontains=normalized)
        )
    if type_value in WORKSPACE_TYPES:
        queryset = queryset.filter(_type_q(type_value))
    if mode in Keyword.MatchMode.values:
        queryset = queryset.filter(match_mode=mode)
    if inactive:
        queryset = queryset.filter(is_active=False)

    total_channels = Channel.objects.count()
    threshold = CategorizationSettings.current().frequent_threshold
    if frequent:
        if total_channels <= 0:
            queryset = queryset.none()
        else:
            queryset = queryset.filter(
                match_count__gt=(total_channels * threshold) / 100.0
            )
    sort = (request.GET.get("sort") or "").strip()
    direction = "-" if (request.GET.get("dir") or "asc") == "desc" else ""
    if sort in {"match_count", "phrase", "score_posts", "score_name"}:
        ordering = [f"{direction}{sort}", "-id"]
    else:
        ordering = ["category__group", "category__name", "phrase", "id"]
    queryset = queryset.select_related("category").order_by(*ordering)
    return queryset, {
        "query": query,
        "type": type_value if type_value in WORKSPACE_TYPES else "",
        "mode": mode if mode in Keyword.MatchMode.values else "",
        "inactive": inactive,
        "frequent": frequent,
        "threshold": threshold,
        "total_channels": total_channels,
    }


def _decorate_keywords(keywords, total_channels: int, threshold: int):
    rows = list(keywords)
    for keyword in rows:
        keyword.work_type = keyword_type(
            keyword.score_name, keyword.score_bio, keyword.score_posts
        )
        keyword.work_type_label = keyword_type_label(
            keyword.score_name, keyword.score_bio, keyword.score_posts
        )
        keyword.is_frequent = (
            total_channels > 0
            and keyword.match_count * 100 > total_channels * threshold
        )
    return rows


def _row_context(request, highlight_query: str = "") -> dict:
    return {
        "categories": Category.objects.order_by("name"),
        "strength_labels": STRENGTH_LABELS,
        "type_labels": {"strong": "قوی", "weak": "ضعیف", "penalty": "جریمه"},
        "strength_scores": STRENGTH_SCORES,
        "csrf_token": get_token(request),
        "highlight_query": highlight_query,
        "match_modes": Keyword.MatchMode.choices,
    }


def _workspace_rows_html(
    rows, request, highlight_query: str = "", category_id=None
) -> str:
    context = _row_context(request, highlight_query)
    context["keywords"] = rows
    context["category_id"] = category_id
    return render_to_string("categories/_keyword_rows.html", context, request=request)


def _workspace_categories():
    categories = list(
        Category.objects.annotate(
            keyword_total=Count("keywords", distinct=True),
            strong_count=Count(
                "keywords",
                filter=Q(
                    keywords__score_name=6,
                    keywords__score_bio=4,
                    keywords__score_posts=2,
                ),
                distinct=True,
            ),
            weak_count=Count(
                "keywords",
                filter=Q(
                    keywords__score_name=3,
                    keywords__score_bio=2,
                    keywords__score_posts=1,
                ),
                distinct=True,
            ),
            penalty_count=Count(
                "keywords",
                filter=Q(
                    keywords__score_name=-6,
                    keywords__score_bio=-4,
                    keywords__score_posts=0,
                ),
                distinct=True,
            ),
            inactive_count=Count(
                "keywords", filter=Q(keywords__is_active=False), distinct=True
            ),
            channel_count=Count(
                "channel_categories",
                filter=Q(channel_categories__is_excluded=False),
                distinct=True,
            ),
        ).order_by("group", "name")
    )
    categories.sort(key=lambda item: (not item.group, item.group, item.name))
    return categories


def _category_counts_payload() -> dict:
    payload = {}
    for category in _workspace_categories():
        payload[str(category.pk)] = {
            "total": category.keyword_total,
            "strong": category.strong_count,
            "weak": category.weak_count,
            "penalty": category.penalty_count,
            "inactive": category.inactive_count,
            "channels": category.channel_count,
        }
    return {
        "categories": payload,
        "total_keywords": Keyword.objects.count(),
        "total_channels": Channel.objects.count(),
    }


def _workspace_context(request, **extra) -> dict:
    categories = _workspace_categories()
    groups: list[dict] = []
    for category in categories:
        # Compatibility aliases used by older pages/tests.
        category.keyword_count = category.keyword_total
        category.live_channel_count = category.channel_count
        group_name = category.group or "بدون گروه"
        if not groups or groups[-1]["name"] != group_name:
            groups.append({"name": group_name, "categories": []})
        groups[-1]["categories"].append(category)

    version = version_state()
    threshold = version["frequent_threshold"]
    import_report = request.session.pop("keyword_import_report", None)
    workspace_config = {
        "categoryUrlTemplate": reverse(
            "categories:workspace_category_keywords", args=[999999]
        ).replace("999999", "__ID__"),
        "searchUrl": reverse("categories:workspace_search"),
        "addUrl": reverse("categories:workspace_keyword_add"),
        "bulkAddUrl": reverse("categories:workspace_keyword_bulk_add"),
        "renameUrlTemplate": reverse(
            "categories:workspace_keyword_rename", args=[999999]
        ).replace("999999", "__ID__"),
        "typeUrlTemplate": reverse(
            "categories:workspace_keyword_type", args=[999999]
        ).replace("999999", "__ID__"),
        "updateUrlTemplate": reverse(
            "categories:workspace_keyword_update", args=[999999]
        ).replace("999999", "__ID__"),
        "scoresUrlTemplate": reverse(
            "categories:workspace_keyword_scores", args=[999999]
        ).replace("999999", "__ID__"),
        "toggleUrlTemplate": reverse(
            "categories:workspace_keyword_toggle", args=[999999]
        ).replace("999999", "__ID__"),
        "deleteUrlTemplate": reverse(
            "categories:workspace_keyword_delete", args=[999999]
        ).replace("999999", "__ID__"),
        "countsUrl": reverse("categories:workspace_counts"),
        "categoryAddUrl": reverse("categories:workspace_category_add"),
        "categoryRenameUrlTemplate": reverse(
            "categories:workspace_category_rename", args=[999999]
        ).replace("999999", "__ID__"),
        "categoryUpdateUrlTemplate": reverse(
            "categories:workspace_category_update", args=[999999]
        ).replace("999999", "__ID__"),
        "categoryDeletePreviewUrlTemplate": reverse(
            "categories:workspace_category_delete_preview", args=[999999]
        ).replace("999999", "__ID__"),
        "categoryDeleteUrlTemplate": reverse(
            "categories:workspace_category_delete", args=[999999]
        ).replace("999999", "__ID__"),
        "categoryMergeUrlTemplate": reverse(
            "categories:workspace_category_merge", args=[999999]
        ).replace("999999", "__ID__"),
        "groupRenameUrl": reverse("categories:workspace_group_rename"),
        "quickAddUrl": reverse("categories:workspace_keyword_add"),
        "settingsUrl": reverse("categories:workspace_settings"),
        "previewUrl": reverse("categories:preview"),
        "importUrl": reverse("categories:keyword_import"),
        "exportUrl": reverse("categories:workspace_export"),
        "categorizeUrl": reverse("categories:categorize_start"),
        "csrfToken": get_token(request),
        "threshold": settings.EXPORT_ASYNC_THRESHOLD,
    }
    context = {
        "page_title": "دسته‌ها و کلیدواژه‌ها",
        "page_subtitle": "مدیریت فشردهٔ دسته‌ها، کلیدواژه‌ها و دسته‌بندی خودکار",
        "active_nav": NAV,
        "groups": groups,
        "categories": categories,
        "total_keywords": Keyword.objects.count(),
        "total_channels": Channel.objects.count(),
        "frequent_threshold": threshold,
        "keywords_dirty": version["dirty"],
        "keywords_version": version["keywords_version"],
        "categorized_version": version["categorized_version"],
        "import_report": import_report,
        "workspace_config": workspace_config,
        "strength_labels": STRENGTH_LABELS,
        "strength_scores": STRENGTH_SCORES,
        "settings_form": CategorizationSettingsForm(
            instance=CategorizationSettings.current()
        ),
        "category_form": CategoryForm(),
        "files": _xlsx_files(),
        "open_panel": (request.GET.get("panel") or "").strip(),
        "active_job": running_job(),
        "jobs": CategorizationJob.objects.all()[:6],
        "exclusions": (
            ChannelCategory.objects.filter(is_excluded=True)
            .select_related("channel", "category")
            .order_by("category__name", "channel__channel_id")[:100]
        ),
        "exclusion_form": ExclusionForm(),
        "uncategorized_count": Channel.objects.exclude(
            pk__in=ChannelCategory.objects.filter(is_excluded=False).values(
                "channel_id"
            )
        ).count(),
    }
    initial_search = None
    if any(
        request.GET.get(key)
        for key in ("q", "category", "type", "mode", "inactive", "frequent")
    ):
        search_qs, search_state = _workspace_filters(request)
        search_rows = _decorate_keywords(
            search_qs,
            search_state["total_channels"],
            search_state["threshold"],
        )
        grouped: dict[int, list[Keyword]] = {}
        for keyword in search_rows:
            grouped.setdefault(keyword.category_id, []).append(keyword)
        search_groups = []
        for category_id, items in grouped.items():
            category = items[0].category
            search_groups.append(
                {
                    "id": category_id,
                    "name": category.name,
                    "group": category.group or "بدون گروه",
                    "count": len(items),
                    "html": _workspace_rows_html(
                        items, request, search_state["query"], category_id
                    ),
                }
            )
        initial_search = {"groups": search_groups, "total": len(search_rows)}
    context["initial_search"] = initial_search
    context.update(extra)
    return context


def keyword_workspace(request):
    return render(
        request,
        "categories/workspace.html",
        _workspace_context(request),
    )


@require_GET
def workspace_category_keywords(request, pk: int):
    category = get_object_or_404(Category, pk=pk)
    queryset, state = _workspace_filters(
        request, Keyword.objects.filter(category=category)
    )
    rows = _decorate_keywords(
        queryset, state["total_channels"], state["threshold"]
    )
    return JsonResponse(
        {
            "ok": True,
            "category_id": category.pk,
            "count": len(rows),
            "html": _workspace_rows_html(
                rows, request, state["query"], category.pk
            ),
            "counts": _category_counts_payload(),
        }
    )


@require_GET
def workspace_search(request):
    queryset, state = _workspace_filters(request)
    rows = _decorate_keywords(
        queryset, state["total_channels"], state["threshold"]
    )
    grouped: dict[int, list[Keyword]] = {}
    for keyword in rows:
        grouped.setdefault(keyword.category_id, []).append(keyword)
    groups = []
    for category_id, items in grouped.items():
        category = items[0].category
        groups.append(
            {
                "id": category_id,
                "name": category.name,
                "group": category.group or "بدون گروه",
                "count": len(items),
                "html": _workspace_rows_html(
                    items, request, state["query"], category_id
                ),
            }
        )
    return JsonResponse(
        {
            "ok": True,
            "groups": groups,
            "total": len(rows),
            "counts": _category_counts_payload(),
        }
    )


@require_GET
def workspace_counts(request):
    return JsonResponse({"ok": True, "counts": _category_counts_payload()})


@require_POST
def workspace_keyword_add(request):
    form = KeywordForm(request.POST)
    if not form.is_valid():
        phrase_error = form.errors.get("phrase")
        message = (
            phrase_error[0]
            if phrase_error
            else _form_errors(form)
        )
        return JsonResponse(
            {
                "ok": False,
                "message": message,
                "duplicates": 1 if phrase_error else 0,
                "errors": _form_errors(form),
            },
            status=400,
        )
    keyword = form.save()
    return JsonResponse(
        {
            "ok": True,
            "keyword_id": keyword.pk,
            "counts": _category_counts_payload(),
            "message": "کلیدواژه اضافه شد.",
        }
    )


@require_POST
def workspace_keyword_bulk_add(request):
    category = Category.objects.filter(pk=request.POST.get("category")).first()
    if category is None:
        return JsonResponse(
            {"ok": False, "message": "دسته معتبر نیست."}, status=400
        )
    pending, duplicates, invalid = _bulk_keyword_objects(
        category,
        (request.POST.get("lines") or "").splitlines(),
        request.POST.get("strength") or "strong",
    )
    created = 0
    if pending:
        Keyword.objects.bulk_create(pending, batch_size=500, ignore_conflicts=True)
        created = len(pending)
        bump_keywords_version()
    return JsonResponse(
        {
            "ok": True,
            "created": created,
            "duplicates": duplicates,
            "invalid": invalid,
            "counts": _category_counts_payload(),
            "message": (
                f"{created} کلیدواژه اضافه شد؛ {duplicates} تکراری رد شد؛ "
                f"{invalid} خط نامعتبر."
            ),
        }
    )


@require_POST
def workspace_keyword_update(request, pk: int):
    keyword = get_object_or_404(Keyword, pk=pk)
    source_category_id = keyword.category_id
    form = KeywordForm(request.POST, instance=keyword)
    if not form.is_valid():
        return JsonResponse(
            {
                "ok": False,
                "message": _form_errors(form),
                "errors": _form_errors(form),
            },
            status=400,
        )
    keyword = form.save()
    return JsonResponse(
        {
            "ok": True,
            "source_category_id": source_category_id,
            "category_id": keyword.category_id,
            "moved": keyword.category_id != source_category_id,
            "counts": _category_counts_payload(),
            "message": "کلیدواژه ویرایش شد.",
        }
    )


@require_POST
def workspace_keyword_scores(request, pk: int):
    keyword = get_object_or_404(Keyword, pk=pk)
    fields: list[str] = []
    for field_name in ("score_name", "score_bio", "score_posts"):
        if field_name not in request.POST:
            continue
        raw = request.POST.get(field_name)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return JsonResponse(
                {"ok": False, "message": "امتیاز واردشده معتبر نیست."}, status=400
            )
        setattr(keyword, field_name, value)
        fields.append(field_name)
    if "match_mode" in request.POST:
        mode = (request.POST.get("match_mode") or "").strip()
        if mode not in Keyword.MatchMode.values:
            return JsonResponse(
                {"ok": False, "message": "حالت تطبیق معتبر نیست."}, status=400
            )
        keyword.match_mode = mode
        fields.append("match_mode")
    if not fields:
        return JsonResponse(
            {"ok": False, "message": "هیچ تغییری ارسال نشد."}, status=400
        )
    if "score_name" in fields:
        keyword.weight = int(round((keyword.score_name or 0) / 3))
        fields.append("weight")
    keyword.save(update_fields=fields)
    bump_keywords_version()
    return JsonResponse(
        {
            "ok": True,
            "keyword_id": keyword.pk,
            "score_name": keyword.score_name,
            "score_bio": keyword.score_bio,
            "score_posts": keyword.score_posts,
            "match_mode": keyword.match_mode,
            "type": keyword_type(
                keyword.score_name, keyword.score_bio, keyword.score_posts
            ),
            "type_label": keyword_type_label(
                keyword.score_name, keyword.score_bio, keyword.score_posts
            ),
            "counts": _category_counts_payload(),
            "message": "امتیاز/حالت تطبیق کلیدواژه ذخیره شد.",
        }
    )


@require_POST
def workspace_keyword_toggle(request, pk: int):
    keyword = get_object_or_404(Keyword, pk=pk)
    keyword.is_active = not keyword.is_active
    keyword.save(update_fields=["is_active"])
    return JsonResponse(
        {
            "ok": True,
            "is_active": keyword.is_active,
            "counts": _category_counts_payload(),
        }
    )


@require_POST
def workspace_keyword_delete(request, pk: int):
    keyword = get_object_or_404(Keyword, pk=pk)
    category_id = keyword.category_id
    keyword.delete()
    return JsonResponse(
        {
            "ok": True,
            "category_id": category_id,
            "counts": _category_counts_payload(),
        }
    )


@require_POST
def workspace_keyword_rename(request, pk: int):
    keyword = get_object_or_404(Keyword, pk=pk)
    phrase = (request.POST.get("phrase") or "").strip()
    if not phrase:
        return JsonResponse(
            {"ok": False, "message": "عبارت کلیدواژه خالی است."}, status=400
        )
    duplicate = Keyword.objects.filter(
        category=keyword.category, phrase_norm=normalize_fa(phrase)
    ).exclude(pk=keyword.pk)
    if duplicate.exists():
        return JsonResponse(
            {"ok": False, "message": "این کلیدواژه در همین دسته وجود دارد."},
            status=400,
        )
    keyword.phrase = phrase
    keyword.save(update_fields=["phrase"])
    bump_keywords_version()
    return JsonResponse(
        {
            "ok": True,
            "keyword_id": keyword.pk,
            "phrase": keyword.phrase,
            "counts": _category_counts_payload(),
        }
    )


@require_POST
def workspace_keyword_type(request, pk: int):
    keyword = get_object_or_404(Keyword, pk=pk)
    strength = (request.POST.get("strength") or "").strip()
    if strength not in STRENGTH_SCORES:
        return JsonResponse(
            {"ok": False, "message": "نوع کلیدواژه معتبر نیست."}, status=400
        )
    (
        keyword.score_name,
        keyword.score_bio,
        keyword.score_posts,
    ) = STRENGTH_SCORES[strength]
    keyword.save(update_fields=["score_name", "score_bio", "score_posts"])
    bump_keywords_version()
    return JsonResponse(
        {
            "ok": True,
            "keyword_id": keyword.pk,
            "type": strength,
            "type_label": STRENGTH_LABELS.get(strength, strength),
            "counts": _category_counts_payload(),
            "message": "نوع کلیدواژه تغییر کرد.",
        }
    )


@require_POST
def workspace_category_add(request):
    name = (request.POST.get("name") or "").strip()
    if not name:
        return JsonResponse(
            {"ok": False, "message": "نام دسته را وارد کنید."}, status=400
        )
    if Category.objects.filter(name=name).exists():
        return JsonResponse(
            {"ok": False, "message": "دسته‌ای با این نام وجود دارد."}, status=400
        )
    color = (request.POST.get("color") or "#2f6fed").strip()
    if not _valid_color(color):
        return JsonResponse(
            {"ok": False, "message": "رنگ باید به شکل #RRGGBB باشد."}, status=400
        )
    category = Category.objects.create(
        name=name,
        group=(request.POST.get("group") or "").strip()[:120],
        color=color,
        is_active=_truthy(request.POST.get("is_active"), default=True),
        is_commercial=_truthy(request.POST.get("is_commercial"), default=False),
    )
    return JsonResponse(
        {
            "ok": True,
            "category_id": category.pk,
            "message": "دسته ساخته شد.",
            "counts": _category_counts_payload(),
        }
    )


@require_POST
def workspace_category_rename(request, pk: int):
    category = get_object_or_404(Category, pk=pk)
    name = (request.POST.get("name") or "").strip()
    if not name:
        return JsonResponse(
            {"ok": False, "message": "نام دسته خالی است."}, status=400
        )
    duplicate = Category.objects.filter(name=name).exclude(pk=category.pk)
    if duplicate.exists():
        return JsonResponse(
            {"ok": False, "message": "دسته‌ای با این نام وجود دارد."}, status=400
        )
    category.name = name
    category.save(update_fields=["name"])
    return JsonResponse(
        {"ok": True, "category_id": category.pk, "name": category.name}
    )


@require_POST
def workspace_category_update(request, pk: int):
    category = get_object_or_404(Category, pk=pk)
    fields: list[str] = []
    if "color" in request.POST:
        color = (request.POST.get("color") or "").strip()
        if not _valid_color(color):
            return JsonResponse(
                {"ok": False, "message": "رنگ باید به شکل #RRGGBB باشد."},
                status=400,
            )
        category.color = color
        fields.append("color")
    if "group" in request.POST:
        category.group = (request.POST.get("group") or "").strip()[:120]
        fields.append("group")
    if "is_active" in request.POST:
        category.is_active = _truthy(request.POST.get("is_active"))
        fields.append("is_active")
    was_commercial = category.is_commercial
    if "is_commercial" in request.POST:
        category.is_commercial = _truthy(request.POST.get("is_commercial"))
        fields.append("is_commercial")
    if fields:
        category.save(update_fields=fields)
    if "is_commercial" in fields and category.is_commercial != was_commercial:
        refresh_is_shop()
    return JsonResponse(
        {
            "ok": True,
            "category_id": category.pk,
            "is_active": category.is_active,
            "is_commercial": category.is_commercial,
            "color": category.color,
            "group": category.group,
            "counts": _category_counts_payload(),
        }
    )


@require_GET
def workspace_category_delete_preview(request, pk: int):
    category = get_object_or_404(Category, pk=pk)
    return JsonResponse({"ok": True, "impact": _category_impact(category)})


@require_POST
def workspace_category_delete(request, pk: int):
    category = get_object_or_404(Category, pk=pk)
    impact = _category_impact(category)
    if _truthy(request.POST.get("deactivate")):
        category.is_active = False
        category.save(update_fields=["is_active"])
        return JsonResponse(
            {
                "ok": True,
                "deactivated": True,
                "message": "دسته غیرفعال شد؛ اطلاعات آن دست‌نخورده ماند.",
                "counts": _category_counts_payload(),
            }
        )
    if impact["manual_links"] and not _truthy(request.POST.get("confirm_manual")):
        return JsonResponse(
            {
                "ok": False,
                "needs_manual_confirmation": True,
                "impact": impact,
                "message": (
                    "این دسته سابقهٔ دستی دارد. برای حذف کامل، تأیید جداگانه لازم است."
                ),
            },
            status=409,
        )
    with suspend_version_bumps():
        had_keywords = category.keywords.exists()
        category.delete()
    if had_keywords:
        bump_keywords_version()
    refresh_is_shop()
    return JsonResponse(
        {
            "ok": True,
            "deleted": True,
            "message": "دسته و کلیدواژه‌های آن حذف شد.",
            "counts": _category_counts_payload(),
        }
    )


@require_POST
def workspace_category_merge(request, pk: int):
    source = get_object_or_404(Category, pk=pk)
    target_id = request.POST.get("target")
    target = Category.objects.filter(pk=target_id).first()
    if target is None:
        return JsonResponse(
            {"ok": False, "message": "دستهٔ مقصد معتبر نیست."}, status=400
        )
    if target.pk == source.pk:
        return JsonResponse(
            {"ok": False, "message": "دستهٔ مقصد باید متفاوت باشد."}, status=400
        )
    moved_keywords = 0
    duplicate_keywords = 0
    moved_links = 0
    duplicate_links = 0
    with transaction.atomic():
        target_norms = set(
            target.keywords.values_list("phrase_norm", flat=True)
        )
        for keyword in source.keywords.all():
            if keyword.phrase_norm in target_norms:
                keyword.delete()
                duplicate_keywords += 1
            else:
                keyword.category = target
                keyword.save(update_fields=["category"])
                target_norms.add(keyword.phrase_norm)
                moved_keywords += 1
        target_channels = set(
            target.channel_categories.values_list("channel_id", flat=True)
        )
        for link in source.channel_categories.all():
            if link.channel_id in target_channels:
                link.delete()
                duplicate_links += 1
            else:
                link.category = target
                link.save(update_fields=["category"])
                target_channels.add(link.channel_id)
                moved_links += 1
        source.delete()
    if moved_keywords or duplicate_keywords:
        bump_keywords_version()
    refresh_is_shop()
    return JsonResponse(
        {
            "ok": True,
            "target_id": target.pk,
            "moved_keywords": moved_keywords,
            "duplicate_keywords": duplicate_keywords,
            "moved_links": moved_links,
            "duplicate_links": duplicate_links,
            "counts": _category_counts_payload(),
            "message": (
                f"دسته در «{target.name}» ادغام شد؛ "
                f"{moved_keywords} کلیدواژه منتقل و {duplicate_keywords} تکراری حذف شد."
            ),
        }
    )


@require_POST
def workspace_group_rename(request):
    old = (request.POST.get("old") or "").strip()
    new = (request.POST.get("new") or "").strip()[:120]
    if not old or old == "بدون گروه":
        return JsonResponse(
            {"ok": False, "message": "این گروه قابل تغییر نام نیست."}, status=400
        )
    if not new:
        return JsonResponse(
            {"ok": False, "message": "نام گروه خالی است."}, status=400
        )
    updated = Category.objects.filter(group=old).update(group=new)
    return JsonResponse(
        {
            "ok": True,
            "old": old,
            "new": new,
            "updated": updated,
            "message": f"نام گروه برای {updated} دسته تغییر کرد.",
        }
    )


@require_POST
def workspace_settings(request):
    instance = CategorizationSettings.load()
    fields = [
        "min_score",
        "posts_cap",
        "posts_only_min_score",
        "strong_score",
        "relative_cutoff",
        "max_categories",
        "post_limit",
    ]
    errors = []
    if any(field in request.POST for field in fields):
        form = CategorizationSettingsForm(request.POST, instance=instance)
        if form.is_valid():
            form.save()
        else:
            errors.append(_form_errors(form))
    raw = request.POST.get("frequent_threshold")
    if raw not in (None, ""):
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = -1
        if 0 <= value <= 100:
            instance.frequent_threshold = value
            instance.save(update_fields=["frequent_threshold"])
        else:
            errors.append("آستانهٔ پرتکرار باید یک عدد بین ۰ تا ۱۰۰ باشد.")
    if errors:
        messages.error(request, " | ".join(errors))
    else:
        messages.success(request, "تنظیمات دسته‌بندی ذخیره شد.")
    return redirect("categories:workspace")


@require_GET
def keyword_export_view(request):
    return keyword_excel_response()


# --- Exclusions -------------------------------------------------------------


@require_POST
def exclude_category(request):
    form = ExclusionForm(request.POST)
    if not form.is_valid():
        messages.error(request, _form_errors(form))
        return redirect("categories:list")
    channel = Channel.objects.filter(
        channel_id=form.cleaned_data["channel_id"]
    ).first()
    if channel is None:
        messages.error(request, "کانالی با این شناسه پیدا نشد.")
        return redirect("categories:list")
    category = form.cleaned_data["category"]
    ChannelCategory.objects.update_or_create(
        channel=channel,
        category=category,
        defaults={
            "score": 0,
            "source": ChannelCategory.Source.NAME,
            "source_type": ChannelCategory.SourceType.MANUAL,
            "matched_keywords": [],
            "rank": 0,
            "level": ChannelCategory.Level.PROBABLE,
            "is_excluded": True,
        },
    )
    refresh_is_shop([channel.pk])
    messages.success(request, "این دسته برای کانال مستثنی شد.")
    return redirect("categories:list")


@require_POST
def remove_exclusion(request, pk: int):
    link = get_object_or_404(ChannelCategory, pk=pk, is_excluded=True)
    channel_id = link.channel_id
    link.delete()
    refresh_is_shop([channel_id])
    messages.success(request, "استثنا برداشته شد.")
    return redirect("categories:list")


# --- Categorization jobs ----------------------------------------------------


@require_POST
def categorize_start(request):
    active = running_job()
    if active is not None:
        messages.error(request, "یک دسته‌بندی در حال اجراست؛ تا پایان آن صبر کنید.")
        return redirect("categories:list")
    job = CategorizationJob.objects.create(
        only_uncategorized=request.POST.get("only_uncategorized") == "on"
    )
    start_job(job)
    return redirect("categories:job", pk=job.pk)


def categorize_job(request, pk: int):
    job = get_object_or_404(CategorizationJob, pk=pk)
    return render(
        request,
        "categories/job.html",
        {
            "page_title": "دسته‌بندی خودکار",
            "page_subtitle": "فقط بدون دسته"
            if job.only_uncategorized
            else "همه کانال‌ها",
            "active_nav": NAV,
            "job": job,
            "summary": job.summary or {},
            "is_running": job.status
            in {CategorizationJob.Status.PENDING, CategorizationJob.Status.RUNNING},
        },
    )


@require_GET
def categorize_status(request, pk: int):
    job = get_object_or_404(CategorizationJob, pk=pk)
    return JsonResponse(
        {
            "id": job.pk,
            "status": job.status,
            "status_label": job.get_status_display(),
            "progress": job.progress,
            "counters": {
                "total_channels": job.total_channels,
                "categorized": job.categorized,
                "links_created": job.links_created,
                "skipped_excluded": job.skipped_excluded,
            },
            "error": job.error,
            "started_at": job.started_at.isoformat() if job.started_at else None,
            "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        }
    )


# --- Helpers ----------------------------------------------------------------


def _truthy(value, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "on", "yes"}


def _valid_color(value: str) -> bool:
    import re

    return bool(re.fullmatch(r"#[0-9a-fA-F]{6}", value or ""))


def _category_impact(category: Category) -> dict:
    links = category.channel_categories.all()
    return {
        "category_id": category.pk,
        "name": category.name,
        "group": category.group or "بدون گروه",
        "keyword_count": category.keywords.count(),
        "active_links": links.filter(is_excluded=False).count(),
        "auto_links": links.filter(
            is_excluded=False, source_type=ChannelCategory.SourceType.AUTO
        ).count(),
        "manual_links": links.filter(
            source_type=ChannelCategory.SourceType.MANUAL
        ).count(),
        "excluded_links": links.filter(is_excluded=True).count(),
    }


def _xlsx_files() -> list[str]:
    directory = Path(settings.DATA_INPUT_DIR)
    if not directory.is_dir():
        return []
    return sorted((path.name for path in directory.glob("*.xlsx")), key=str.lower)


def _parse_sample_size(raw) -> int:
    if raw in (None, ""):
        return 1000
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 1000
    return max(0, value)


def _form_errors(form) -> str:
    parts = []
    for field, errors in form.errors.items():
        label = form.fields[field].label if field in form.fields else field
        parts.append(f"{label}: {'؛ '.join(errors)}")
    return " | ".join(parts) or "خطای نامعتبر."


def _back_to_keywords(request) -> str:
    target = request.POST.get("next") or request.GET.get("next")
    if target == "workspace":
        return reverse("categories:workspace")
    url = "/categories/keywords/"
    category = request.POST.get("back_category") or request.GET.get("category")
    if category:
        url += f"?category={category}"
    return url


def _default_mode(phrase: str) -> str:
    from .keyword_import import default_match_mode

    return default_match_mode(phrase)
