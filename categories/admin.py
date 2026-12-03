"""Admin registration for categories (debug only)."""

from django.contrib import admin

from .models import (
    CategorizationJob,
    CategorizationSettings,
    Category,
    ChannelCategory,
    Keyword,
)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "group", "color", "is_commercial", "is_active")
    list_filter = ("is_active", "is_commercial")
    search_fields = ("name", "group")


@admin.register(Keyword)
class KeywordAdmin(admin.ModelAdmin):
    list_display = (
        "phrase",
        "category",
        "match_mode",
        "score_name",
        "score_bio",
        "score_posts",
        "is_active",
    )
    list_filter = ("match_mode", "is_active", "category")
    search_fields = ("phrase", "phrase_norm")
    list_select_related = ("category",)


@admin.register(ChannelCategory)
class ChannelCategoryAdmin(admin.ModelAdmin):
    list_display = (
        "channel",
        "category",
        "score",
        "rank",
        "level",
        "source",
        "source_type",
        "is_excluded",
    )
    list_filter = ("source", "source_type", "level", "is_excluded", "category")
    search_fields = ("channel__channel_id", "category__name")
    raw_id_fields = ("channel",)
    list_select_related = ("channel", "category")


@admin.register(CategorizationSettings)
class CategorizationSettingsAdmin(admin.ModelAdmin):
    list_display = (
        "min_score",
        "posts_cap",
        "posts_only_min_score",
        "strong_score",
        "relative_cutoff",
        "max_categories",
        "post_limit",
    )


@admin.register(CategorizationJob)
class CategorizationJobAdmin(admin.ModelAdmin):
    list_display = ("created_at", "status", "progress", "categorized", "links_created")
    list_filter = ("status", "only_uncategorized")
