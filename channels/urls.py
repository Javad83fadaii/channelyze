from django.urls import path

from . import views

app_name = "channels"

urlpatterns = [
    path("", views.channel_list, name="list"),
    path("data/", views.channel_data, name="data"),
    path("saved/", views.save_filter, name="save_filter"),
    path("saved/<int:pk>/delete/", views.delete_filter, name="delete_filter"),
    path("export-job/", views.export_job_start, name="export_job_start"),
    path(
        "export-job/<str:token>/",
        views.export_job_status,
        name="export_job_status",
    ),
    path(
        "export-job/<str:token>/download/",
        views.export_job_download,
        name="export_job_download",
    ),
    path("export/<str:fmt>/", views.export_channels, name="export"),
    path(
        "<str:channel_id>/admins/add/",
        views.channel_admin_add,
        name="admin_add",
    ),
    path(
        "<str:channel_id>/admins/<int:pk>/status/",
        views.channel_admin_status,
        name="admin_status",
    ),
    path(
        "<str:channel_id>/categories/add/",
        views.channel_category_add,
        name="category_add",
    ),
    path(
        "<str:channel_id>/categories/<int:pk>/remove/",
        views.channel_category_remove,
        name="category_remove",
    ),
    path(
        "<str:channel_id>/categories/<int:pk>/restore/",
        views.channel_category_restore,
        name="category_restore",
    ),
    path(
        "<str:channel_id>/categories/<int:pk>/primary/",
        views.channel_category_primary,
        name="category_primary",
    ),
    path("<str:channel_id>/", views.channel_detail, name="detail"),
]
