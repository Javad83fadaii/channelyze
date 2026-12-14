"""In-process background job for admin extraction.

Like the channel export registry, this is intentionally small: the panel is a
single local process and the job state is transient.
"""

from __future__ import annotations

import threading
import time
import uuid

from django.conf import settings
from django.db import close_old_connections

from channels.admin_extraction import extract_admins
from channels.models import Channel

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
        _JOBS.pop(token, None)


def _update(token: str, **values) -> None:
    with _LOCK:
        if token in _JOBS:
            _JOBS[token].update(values)


def _run(token: str, scan_posts: bool) -> None:
    close_old_connections()
    job = _JOBS.get(token)
    if not job:
        return
    total = job["total"]

    def progress(done: int, count: int) -> None:
        percent = int((done / count) * 100) if count else 100
        _update(token, done=done, progress=max(0, min(99, percent)))

    try:
        report = extract_admins(scan_posts=scan_posts, progress=progress)
        _update(
            token,
            status="done",
            progress=100,
            done=total,
            result=report.to_dict(),
        )
    except Exception as exc:  # pragma: no cover - defensive background path
        _update(token, status="failed", error=str(exc))
    finally:
        close_old_connections()


def start_extraction(scan_posts: bool) -> str:
    _cleanup()
    token = uuid.uuid4().hex
    total = Channel.objects.count()
    with _LOCK:
        _JOBS[token] = {
            "token": token,
            "status": "running",
            "progress": 0,
            "done": 0,
            "total": total,
            "scan_posts": scan_posts,
            "created_at": time.time(),
            "result": None,
            "error": "",
        }
    if getattr(settings, "ADMIN_EXTRACTION_SYNC_JOBS", False):
        _run(token, scan_posts)
    else:
        thread = threading.Thread(
            target=_run,
            args=(token, scan_posts),
            name=f"admin-extraction-{token[:8]}",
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
                "status",
                "progress",
                "done",
                "total",
                "scan_posts",
                "result",
                "error",
            )
        }
