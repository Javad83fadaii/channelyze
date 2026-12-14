"""Admin registration for channels (debug only)."""

from django.contrib import admin

from .models import (
    AdminBlocklist,
    AdminHandle,
    Channel,
    ChannelAdmin,
    Post,
    SavedFilter,
)


@admin.register(Channel)
class ChannelModelAdmin(admin.ModelAdmin):
    list_display = ("channel_id", "name", "members", "view_percent", "status", "is_shop")
    list_filter = ("status", "is_shop")
    search_fields = ("channel_id", "name", "name_norm")
    readonly_fields = ("name_norm", "bio_norm")


@admin.register(Post)
class PostAdmin(admin.ModelAdmin):
    list_display = ("channel", "post_id", "kind", "views", "is_forwarded", "published_at")
    list_filter = ("kind", "is_forwarded")
    search_fields = ("post_id", "text_norm")
    raw_id_fields = ("channel",)
    list_select_related = ("channel",)


@admin.register(AdminHandle)
class AdminHandleAdmin(admin.ModelAdmin):
    list_display = ("handle", "platform", "status", "is_bot")
    list_filter = ("platform", "status", "is_bot")
    search_fields = ("handle",)
    filter_horizontal = ("channels",)


@admin.register(AdminBlocklist)
class AdminBlocklistAdmin(admin.ModelAdmin):
    list_display = ("pattern", "match_type", "description", "created_at")
    list_filter = ("match_type",)
    search_fields = ("pattern", "description")


@admin.register(ChannelAdmin)
class ChannelAdminAdmin(admin.ModelAdmin):
    list_display = (
        "channel",
        "admin",
        "platform",
        "source",
        "confidence",
        "status",
    )
    list_filter = ("platform", "source", "confidence", "status")
    search_fields = ("admin__handle", "channel__channel_id")
    list_select_related = ("channel", "admin")
    raw_id_fields = ("channel", "admin")


@admin.register(SavedFilter)
class SavedFilterAdmin(admin.ModelAdmin):
    list_display = ("name",)
    search_fields = ("name",)
