"""Run import jobs, in a background thread or inline (tests/dev)."""

import logging
import threading
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.utils import timezone

from categories.keyword_import import KeywordImportError

from .field_specs import DATA_KEYWORDS
from .keyword_service import import_keywords_table
from .models import ImportJob
from .services import ImportBusyError, ImportValidationError, import_channels

logger = logging.getLogger("panel")

_threads: dict[int, threading.Thread] = {}


def running_job() -> ImportJob | None:
    """The single job that may be active at a time (if any)."""
    return (
        ImportJob.objects.filter(
            status__in=[ImportJob.Status.PENDING, ImportJob.Status.RUNNING]
        )
        .order_by("-created_at")
        .first()
    )


def start_job(job: ImportJob) -> None:
    """Start ``job`` in the background (or inline when IMPORTER_SYNC_JOBS)."""
    if settings.IMPORTER_SYNC_JOBS:
        _run_job(job.pk, threaded=False)
        return

    thread = threading.Thread(
        target=_run_job,
        args=(job.pk,),
        kwargs={"threaded": True},
        name=f"import-job-{job.pk}",
        daemon=True,
    )
    _threads[job.pk] = thread
    thread.start()


def _run_job(job_id: int, threaded: bool = True) -> None:
    try:
        job = ImportJob.objects.get(pk=job_id)
        ImportJob.objects.filter(pk=job_id).update(
            status=ImportJob.Status.RUNNING,
            started_at=timezone.now(),
            progress=0,
        )
        if job.data_type == DATA_KEYWORDS:
            report = _run_keywords(job)
        else:
            report = _run_channels(job)

        if job.data_type == DATA_KEYWORDS:
            ImportJob.objects.filter(pk=job_id).update(
                status=ImportJob.Status.DONE,
                progress=100,
                finished_at=timezone.now(),
                total_rows=report.rows,
                created=report.created,
                updated=report.unchanged,
                skipped_older=0,
                rejected=report.invalid,
                posts_created=0,
                summary=report.to_dict(),
                errors_file="",
                error="",
            )
        else:
            ImportJob.objects.filter(pk=job_id).update(
                status=ImportJob.Status.DONE,
                progress=100,
                finished_at=timezone.now(),
                total_rows=report.total_rows,
                created=report.created,
                updated=report.updated,
                skipped_older=report.skipped_older,
                rejected=report.rejected,
                posts_created=report.posts_created,
                summary=report.to_dict(),
                errors_file=report.errors_file,
                error="",
            )
        logger.info(
            "import job %s finished: type=%s rows=%s created=%s rejected=%s",
            job_id,
            job.data_type,
            getattr(report, "total_rows", getattr(report, "rows", 0)),
            report.created,
            getattr(report, "rejected", getattr(report, "invalid", 0)),
        )
    except (ImportValidationError, ImportBusyError, KeywordImportError) as exc:
        _fail(job_id, str(exc))
    except Exception as exc:  # noqa: BLE001 - the UI must show the reason
        logger.exception("import job %s failed", job_id)
        _fail(job_id, str(exc) or exc.__class__.__name__)
    finally:
        _threads.pop(job_id, None)
        if threaded:
            # Each thread gets its own SQLite connection; close it explicitly.
            connection.close()


def _run_channels(job: ImportJob):
    def progress(report, processed: int, total: int) -> None:
        percent = int(processed * 100 / total) if total else 0
        percent = max(0, min(percent, 99))
        ImportJob.objects.filter(pk=job.pk).update(
            progress=percent,
            total_rows=report.total_rows,
            created=report.created,
            updated=report.updated,
            skipped_older=report.skipped_older,
            rejected=report.rejected,
            posts_created=report.posts_created,
        )

    return import_channels(
        job.file_path,
        mode=job.mode,
        dry_run=job.is_preview,
        progress=progress,
        mapping=job.mapping or None,
        source=job.source_spec or None,
    )


def _run_keywords(job: ImportJob):
    ImportJob.objects.filter(pk=job.pk).update(progress=10)
    backup_path = ""
    if job.mode == "replace" and not job.is_preview:
        from categories.keyword_backup import backup_keywords

        backup_path = str(backup_keywords())
    report = import_keywords_table(
        job.file_path,
        mode="replace" if job.mode == "replace" else "add",
        mapping=job.mapping or None,
        source=job.source_spec or None,
        dry_run=job.is_preview,
    )
    if backup_path:
        report.backup_path = backup_path
    if not job.is_preview:
        from categories.engine import refresh_is_shop

        refresh_is_shop()
    ImportJob.objects.filter(pk=job.pk).update(progress=90)
    return report


def _fail(job_id: int, message: str) -> None:
    ImportJob.objects.filter(pk=job_id).update(
        status=ImportJob.Status.FAILED,
        finished_at=timezone.now(),
        error=message,
    )


def errors_file_path(job: ImportJob) -> Path | None:
    """Return the error CSV only when it lives inside logs/ (never arbitrary)."""
    if not job.errors_file:
        return None
    path = Path(job.errors_file).resolve()
    logs = Path(settings.LOGS_DIR).resolve()
    if path.parent != logs or not path.is_file():
        return None
    return path
