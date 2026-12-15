"""Run categorization jobs in a background thread (or inline in tests)."""

from __future__ import annotations

import logging
import threading

from django.conf import settings
from django.db import connection
from django.utils import timezone

from .engine import CategorizationBusyError, categorize_channels
from .models import CategorizationJob

logger = logging.getLogger("panel")

_threads: dict[int, threading.Thread] = {}
_COMPLETIONS: dict[int, object] = {}
_LOCK = threading.Lock()


def running_job() -> CategorizationJob | None:
    return (
        CategorizationJob.objects.filter(
            status__in=[CategorizationJob.Status.PENDING, CategorizationJob.Status.RUNNING]
        )
        .order_by("-created_at")
        .first()
    )


def start_job(job: CategorizationJob, on_complete=None) -> None:
    if on_complete is not None:
        _COMPLETIONS[job.pk] = on_complete
    if getattr(settings, "CATEGORIZATION_SYNC_JOBS", False):
        _run_job(job.pk, threaded=False)
        return
    thread = threading.Thread(
        target=_run_job,
        args=(job.pk,),
        kwargs={"threaded": True},
        name=f"categorize-job-{job.pk}",
        daemon=True,
    )
    _threads[job.pk] = thread
    thread.start()


def _run_job(job_id: int, threaded: bool = True) -> None:
    succeeded = False
    try:
        job = CategorizationJob.objects.get(pk=job_id)
        CategorizationJob.objects.filter(pk=job_id).update(
            status=CategorizationJob.Status.RUNNING,
            started_at=timezone.now(),
            progress=0,
        )

        def progress(report, processed: int, total: int) -> None:
            percent = int(processed * 100 / total) if total else 0
            CategorizationJob.objects.filter(pk=job_id).update(
                progress=max(0, min(percent, 99)),
                total_channels=report.total_channels,
                categorized=report.categorized,
                links_created=report.links_created,
                skipped_excluded=report.skipped_excluded,
            )

        if not _LOCK.acquire(blocking=False):
            raise CategorizationBusyError("یک دسته‌بندی دیگر در حال اجراست.")
        try:
            report = categorize_channels(
                only_uncategorized=job.only_uncategorized, progress=progress
            )
        finally:
            _LOCK.release()

        CategorizationJob.objects.filter(pk=job_id).update(
            status=CategorizationJob.Status.DONE,
            progress=100,
            finished_at=timezone.now(),
            total_channels=report.total_channels,
            categorized=report.categorized,
            links_created=report.links_created,
            skipped_excluded=report.skipped_excluded,
            summary=report.to_dict(),
            error="",
        )
        logger.info(
            "categorize job %s finished: channels=%s categorized=%s links=%s",
            job_id,
            report.total_channels,
            report.categorized,
            report.links_created,
        )
        succeeded = True
    except Exception as exc:  # noqa: BLE001 - the UI must show the reason
        logger.exception("categorize job %s failed", job_id)
        CategorizationJob.objects.filter(pk=job_id).update(
            status=CategorizationJob.Status.FAILED,
            finished_at=timezone.now(),
            error=str(exc) or exc.__class__.__name__,
        )
    finally:
        _threads.pop(job_id, None)
        callback = _COMPLETIONS.pop(job_id, None)
        if succeeded and callback is not None:
            try:
                callback(job_id)
            except Exception:  # noqa: BLE001 - post-job hook must not mask result
                logger.exception("categorize job %s post-completion failed", job_id)
        if threaded:
            connection.close()
