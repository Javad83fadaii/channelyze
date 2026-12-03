"""Importer views: file selection, preview, confirmation and job polling."""

from pathlib import Path

from django.conf import settings
from django.http import FileResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from channels.models import Channel

from .jobs import errors_file_path, running_job, start_job
from .models import ImportJob

PAGE_TITLE = "ایمپورت"
PAGE_SUBTITLE = "ورود کانال‌ها و پست‌ها از فایل CSV"
NAV = "importer"


def _input_dir() -> Path:
    return Path(settings.DATA_INPUT_DIR).resolve()


def _available_files() -> list[dict]:
    directory = _input_dir()
    files = []
    if directory.is_dir():
        for path in sorted(directory.glob("*.csv"), key=lambda item: item.name.lower()):
            try:
                size = path.stat().st_size
            except OSError:
                continue
            files.append({"name": path.name, "size_mb": round(size / 1_048_576, 2)})
    return files


def _index_context(error: str = "") -> dict:
    return {
        "page_title": PAGE_TITLE,
        "page_subtitle": PAGE_SUBTITLE,
        "active_nav": NAV,
        "files": _available_files(),
        "modes": ImportJob.Mode.choices,
        "jobs": ImportJob.objects.all()[:8],
        "active_job": running_job(),
        "max_upload_mb": settings.IMPORTER_MAX_UPLOAD_MB,
        "error": error,
    }


def import_index(request):
    return render(request, "importer/index.html", _index_context())


@require_POST
def import_preview(request):
    return _create_job(request, preview=True)


@require_POST
def import_start(request):
    return _create_job(request, preview=False)


@require_GET
def job_detail(request, pk: int):
    job = get_object_or_404(ImportJob, pk=pk)
    summary = job.summary or {}
    return render(
        request,
        "importer/job.html",
        {
            "page_title": f"{'پیش‌نمایش' if job.is_preview else 'ایمپورت'} {job.file_name}",
            "page_subtitle": job.get_mode_display(),
            "active_nav": NAV,
            "job": job,
            "summary": summary,
            "samples": summary.get("samples", []),
            "rejected_samples": summary.get("rejected_samples", []),
            "status_counts": _status_rows(summary.get("status_counts") or {}),
            "has_errors_file": errors_file_path(job) is not None,
            "is_replace": job.mode == ImportJob.Mode.REPLACE,
            "is_running": job.status
            in {ImportJob.Status.PENDING, ImportJob.Status.RUNNING},
        },
    )


def _status_rows(counts: dict) -> list[dict]:
    """Turn stored status codes into Persian labels for the report."""
    labels = dict(Channel.Status.choices)
    return [
        {"label": labels.get(code, code), "code": code, "count": count}
        for code, count in counts.items()
    ]


@require_GET
def job_status(request, pk: int):
    job = get_object_or_404(ImportJob, pk=pk)
    return JsonResponse(
        {
            "id": job.pk,
            "status": job.status,
            "status_label": job.get_status_display(),
            "progress": job.progress,
            "is_preview": job.is_preview,
            "mode": job.mode,
            "counters": {
                "total_rows": job.total_rows,
                "created": job.created,
                "updated": job.updated,
                "skipped_older": job.skipped_older,
                "rejected": job.rejected,
                "posts_created": job.posts_created,
            },
            "started_at": job.started_at.isoformat() if job.started_at else None,
            "finished_at": job.finished_at.isoformat() if job.finished_at else None,
            "error": job.error,
            "has_errors_file": errors_file_path(job) is not None,
        }
    )


@require_GET
def job_errors(request, pk: int):
    job = get_object_or_404(ImportJob, pk=pk)
    path = errors_file_path(job)
    if path is None:
        return JsonResponse({"detail": "فایل خطایی برای این کار وجود ندارد."}, status=404)
    return FileResponse(
        path.open("rb"),
        as_attachment=True,
        filename=f"import_errors_{job.pk}.csv",
        content_type="text/csv; charset=utf-8",
    )


# --- Internals --------------------------------------------------------------


def _create_job(request, *, preview: bool):
    active = running_job()
    if active is not None:
        return render(
            request,
            "importer/index.html",
            _index_context("یک ایمپورت دیگر در حال اجراست؛ تا پایان آن صبر کنید."),
            status=409,
        )

    try:
        path = _selected_file(request)
        mode = (request.POST.get("mode") or ImportJob.Mode.UPSERT).strip()
        if mode not in ImportJob.Mode.values:
            raise ValueError("حالت ایمپورت نامعتبر است.")
        if not preview and mode == ImportJob.Mode.REPLACE and request.POST.get("confirm") != "yes":
            raise ValueError("برای «حذف همه و ایمپورت مجدد» تأیید دوباره لازم است.")
    except ValueError as exc:
        return render(request, "importer/index.html", _index_context(str(exc)), status=400)

    job = ImportJob.objects.create(
        file_path=str(path),
        file_name=path.name,
        mode=mode,
        is_preview=preview,
    )
    start_job(job)
    return redirect("importer:job", pk=job.pk)


def _selected_file(request) -> Path:
    upload = request.FILES.get("upload_file")
    if upload is not None:
        return _save_upload(upload)

    name = (request.POST.get("file_name") or "").strip()
    if not name:
        raise ValueError("ابتدا یک فایل CSV انتخاب کنید.")
    directory = _input_dir()
    path = (directory / name).resolve()
    if path.parent != directory or path.suffix.lower() != ".csv" or not path.is_file():
        raise ValueError("فایل انتخاب‌شده در پوشه data_input پیدا نشد.")
    return path


def _save_upload(upload) -> Path:
    limit = settings.IMPORTER_MAX_UPLOAD_MB * 1_048_576
    if upload.size > limit:
        raise ValueError(
            f"فایل آپلودی بزرگ‌تر از {settings.IMPORTER_MAX_UPLOAD_MB} مگابایت است؛ "
            "آن را داخل پوشه data_input بگذارید و از لیست انتخاب کنید."
        )
    name = Path(upload.name or "upload.csv").name
    if not name.lower().endswith(".csv"):
        raise ValueError("فقط فایل CSV مجاز است.")

    directory = _input_dir()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    if target.exists():
        stamp = timezone.localtime().strftime("%Y%m%d_%H%M%S")
        target = directory / f"{stamp}_{name}"
    with target.open("wb") as handle:
        for chunk in upload.chunks():
            handle.write(chunk)
    return target.resolve()
