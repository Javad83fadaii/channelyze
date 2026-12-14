from django.urls import path

from . import views

app_name = "admins"

urlpatterns = [
    path("", views.admin_list, name="list"),
    path("export/<str:fmt>/", views.export_admins, name="export"),
    path("blocklist/", views.blocklist_list, name="blocklist"),
    path("blocklist/add/", views.blocklist_add, name="blocklist_add"),
    path(
        "blocklist/<int:pk>/delete/",
        views.blocklist_delete,
        name="blocklist_delete",
    ),
    path(
        "blocklist/apply/",
        views.blocklist_apply,
        name="blocklist_apply",
    ),
    path("extract/", views.extract_start, name="extract_start"),
    path("extract/<str:token>/", views.extract_status, name="extract_status"),
    path("<int:pk>/", views.admin_detail, name="detail"),
    path("<int:pk>/status/", views.admin_status, name="status"),
    path(
        "<int:pk>/not-admin/",
        views.admin_not_admin,
        name="not_admin",
    ),
    path(
        "<int:pk>/channels/<str:channel_id>/status/",
        views.channel_status,
        name="channel_status",
    ),
]
