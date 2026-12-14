"""URL configuration for the panel."""

from django.conf import settings
from django.contrib import admin
from django.contrib.staticfiles.views import serve as static_serve
from django.urls import include, path, re_path

from admins import views as admin_views
from . import views

urlpatterns = [
    # The dashboard was removed in the delivery stage; the channel list is home.
    path("", views.home_redirect, name="home"),
    path("dashboard/", views.home_redirect, name="dashboard"),
    path("healthz/", views.healthz, name="healthz"),
    path("channels/", include("channels.urls")),
    path("categories/", include("categories.urls")),
    path("importer/", include("importer.urls")),
    # Keep the stage-1 URL name ``admins`` for the sidebar and older tests.
    path("admins/", admin_views.admin_list, name="admins"),
    path("admins/", include("admins.urls")),
    path("admin/", admin.site.urls),
]

if not settings.DEBUG:
    # The bundled server runs with DEBUG=False. Serving the local static files
    # through Django's own staticfiles app avoids a third-party dependency.
    urlpatterns += [
        re_path(r"^static/(?P<path>.*)$", static_serve, {"insecure": True}),
    ]

handler404 = "config.views.page_not_found"
handler500 = "config.views.server_error"
