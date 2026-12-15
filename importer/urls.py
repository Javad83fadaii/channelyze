from django.urls import path

from . import views

app_name = "importer"

urlpatterns = [
    path("", views.import_index, name="index"),
    path("upload/", views.import_upload, name="upload"),
    path("mapping/", views.mapping_view, name="mapping"),
    path("preview/", views.import_preview, name="preview"),
    path("start/", views.import_start, name="start"),
    path("templates/<int:pk>/delete/", views.mapping_template_delete, name="template_delete"),
    path("jobs/<int:pk>/", views.job_detail, name="job"),
    path("jobs/<int:pk>/status/", views.job_status, name="job_status"),
    path("jobs/<int:pk>/errors/", views.job_errors, name="job_errors"),
    path("jobs/<int:pk>/pipeline/", views.run_pipeline, name="run_pipeline"),
    path("backups/", views.backups_page, name="backups"),
    path("backups/create/", views.backup_create, name="backup_create"),
    path(
        "backups/<str:name>/delete/",
        views.backup_delete,
        name="backup_delete",
    ),
]
