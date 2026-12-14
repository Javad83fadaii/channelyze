from django.urls import path

from . import views

app_name = "categories"

urlpatterns = [
    path("", views.category_list, name="list"),
    path("add/", views.category_add, name="category_add"),
    path("<int:pk>/edit/", views.category_edit, name="category_edit"),
    path("<int:pk>/delete/", views.category_delete, name="category_delete"),
    path("<int:pk>/toggle/", views.category_toggle, name="category_toggle"),
    path("settings/", views.settings_edit, name="settings_edit"),
    path("preview/", views.preview_view, name="preview"),
    path("workspace/", views.keyword_workspace, name="workspace"),
    path(
        "workspace/category/<int:pk>/keywords/",
        views.workspace_category_keywords,
        name="workspace_category_keywords",
    ),
    path("workspace/search/", views.workspace_search, name="workspace_search"),
    path("workspace/counts/", views.workspace_counts, name="workspace_counts"),
    path(
        "workspace/keywords/add/",
        views.workspace_keyword_add,
        name="workspace_keyword_add",
    ),
    path(
        "workspace/keywords/bulk-add/",
        views.workspace_keyword_bulk_add,
        name="workspace_keyword_bulk_add",
    ),
    path(
        "workspace/keywords/<int:pk>/update/",
        views.workspace_keyword_update,
        name="workspace_keyword_update",
    ),
    path(
        "workspace/keywords/<int:pk>/scores/",
        views.workspace_keyword_scores,
        name="workspace_keyword_scores",
    ),
    path(
        "workspace/keywords/<int:pk>/toggle/",
        views.workspace_keyword_toggle,
        name="workspace_keyword_toggle",
    ),
    path(
        "workspace/keywords/<int:pk>/rename/",
        views.workspace_keyword_rename,
        name="workspace_keyword_rename",
    ),
    path(
        "workspace/keywords/<int:pk>/type/",
        views.workspace_keyword_type,
        name="workspace_keyword_type",
    ),
    path(
        "workspace/keywords/<int:pk>/delete/",
        views.workspace_keyword_delete,
        name="workspace_keyword_delete",
    ),
    path(
        "workspace/categories/add/",
        views.workspace_category_add,
        name="workspace_category_add",
    ),
    path(
        "workspace/categories/<int:pk>/rename/",
        views.workspace_category_rename,
        name="workspace_category_rename",
    ),
    path(
        "workspace/categories/<int:pk>/update/",
        views.workspace_category_update,
        name="workspace_category_update",
    ),
    path(
        "workspace/categories/<int:pk>/delete-preview/",
        views.workspace_category_delete_preview,
        name="workspace_category_delete_preview",
    ),
    path(
        "workspace/categories/<int:pk>/delete/",
        views.workspace_category_delete,
        name="workspace_category_delete",
    ),
    path(
        "workspace/categories/<int:pk>/merge/",
        views.workspace_category_merge,
        name="workspace_category_merge",
    ),
    path(
        "workspace/groups/rename/",
        views.workspace_group_rename,
        name="workspace_group_rename",
    ),
    path(
        "workspace/settings/",
        views.workspace_settings,
        name="workspace_settings",
    ),
    path(
        "workspace/export/",
        views.keyword_export_view,
        name="workspace_export",
    ),
    path("keywords/", views.keyword_list, name="keywords"),
    path("keywords/add/", views.keyword_add, name="keyword_add"),
    path("keywords/bulk/", views.keyword_bulk_add, name="keyword_bulk_add"),
    path("keywords/bulk-edit/", views.keyword_bulk_edit, name="keyword_bulk_edit"),
    path("keywords/import/", views.keyword_import_view, name="keyword_import"),
    path("keywords/<int:pk>/edit/", views.keyword_edit, name="keyword_edit"),
    path("keywords/<int:pk>/delete/", views.keyword_delete, name="keyword_delete"),
    path("keywords/<int:pk>/toggle/", views.keyword_toggle, name="keyword_toggle"),
    path("exclude/", views.exclude_category, name="exclude"),
    path("exclude/<int:pk>/remove/", views.remove_exclusion, name="remove_exclusion"),
    path("categorize/", views.categorize_start, name="categorize_start"),
    path("categorize/<int:pk>/", views.categorize_job, name="job"),
    path("categorize/<int:pk>/status/", views.categorize_status, name="job_status"),
]
