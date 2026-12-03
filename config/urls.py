"""URL configuration for the panel."""

from django.contrib import admin
from django.urls import include, path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("channels/", include("channels.urls")),
    path("categories/", include("categories.urls")),
    path("importer/", include("importer.urls")),
    path("admins/", views.admins, name="admins"),
    path("admin/", admin.site.urls),
]

handler404 = "config.views.page_not_found"
handler500 = "config.views.server_error"
