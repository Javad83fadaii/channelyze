from django.urls import path

from . import views

app_name = "importer"

urlpatterns = [
    path("", views.import_index, name="index"),
    path("preview/", views.import_preview, name="preview"),
    path("start/", views.import_start, name="start"),
    path("jobs/<int:pk>/", views.job_detail, name="job"),
    path("jobs/<int:pk>/status/", views.job_status, name="job_status"),
    path("jobs/<int:pk>/errors/", views.job_errors, name="job_errors"),
]
