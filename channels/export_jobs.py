"""Small in-process registry for long-running channel exports.

The panel is a local, single-process app. Keeping the job state in memory and
the generated file in the system temp directory avoids a database migration
for a transient artifact. Jobs are cleaned up after two hours.
"""

from __future__ import annotations

import csv
import io
import os
import tempfile
import threading
import time
import uuid

from django.db import close_old_connections

from .exports import EXPORT_HEADERS, export_filename, iter_export_rows, write_excel_workbook
from .filters import filtered_channels

_LOCK = threading.Lock()
_JOBS: dict[str, dict] = {}
_TTL_SECONDS = 2 * 60 * 60


def _cleanup() -> None:
    now = time.time()
    stale = [
        token
        for token, job in _JOBS.items()
        if now - job["created_at"] > _TTL_SECONDS
    ]
    for token in stale:
        job = _JOBS.pop(token, None)
        if job and job.get("path"):
            try:
                os.remove(job["path"])
            except OSError:
                pass


def _update(token: str, **values) -> None:
    with _LOCK:
        if token in _JOBS:
            _JOBS[token].update(values)


def _run(token: str, fmt: str, filters) -> None:
    close_old_connections()
    job = _JOBS.get(token)
    if not job:
        return
    path = job["path"]
    total = job["total"]

    def progress(done: int, count: int) -> None:
        percent = int((done / count) * 100) if count else 100
        _update(token, done=done, progress=max(0, min(99, percent)))

    try:
        queryset = filtered_channels(filters)
        with open(path, "wb") as handle:
            if fmt == "csv":
                text = io.TextIOWrapper(handle, encoding="utf-8-sig", newline="")
                writer = csv.writer(text)
                writer.writerow(EXPORT_HEADERS)
                for index, row in enumerate(iter_export_rows(queryset), start=1):
                    writer.writerow(row)
                    if index % 500 == 0:
                        progress(index, total)
                text.flush()
                text.detach()
            else:
                write_excel_workbook(queryset, handle, progress=progress)
        _update(
            token,
            status="done",
            progress=100,
            done=total,
            size=os.path.getsize(path),
        )
    except Exception as exc:  # pragma: no cover - defensive background path
        _update(token, status="failed", error=str(exc))
    finally:
        close_old_connections()


def start_export(fmt: str, filters, total: int) -> str:
    _cleanup()
    token = uuid.uuid4().hex
    extension = "csv" if fmt == "csv" else "xlsx"
    path = os.path.join(
        tempfile.gettempdir(), f"channels-export-{token}.{extension}"
    )
    with _LOCK:
        _JOBS[token] = {
            "token": token,
            "format": extension,
            "status": "running",
            "progress": 0,
            "done": 0,
            "total": total,
            "path": path,
            "created_at": time.time(),
            "filename": export_filename(extension),
            "size": 0,
            "error": "",
        }
    thread = threading.Thread(
        target=_run,
        args=(token, fmt, filters),
        name=f"channel-export-{token[:8]}",
        daemon=True,
    )
    thread.start()
    return token


def get_job(token: str) -> dict | None:
    with _LOCK:
        job = _JOBS.get(token)
        if not job:
            return None
        return {
            key: job[key]
            for key in (
                "token",
                "format",
                "status",
                "progress",
                "done",
                "total",
                "filename",
                "size",
                "error",
            )
        }


def job_path(token: str) -> str | None:
    with _LOCK:
        job = _JOBS.get(token)
        return job.get("path") if job else None
