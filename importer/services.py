"""Streaming CSV import for channels and posts.

The service is UI independent: the management command, the background jobs and
the panel views all call :func:`import_channels`. The file is streamed row by
row and written in batches of ``BATCH_SIZE`` channels, so a 300 MB CSV never
lands in memory as a whole.

Modes
-----
``upsert`` (default)
    Existing channels are updated in place. When the stored ``extracted_at``
    is newer than the incoming row, the row is skipped (``skipped_older``).
``replace``
    The database is backed up, manual category links are snapshotted, all
    channels are deleted and the file is imported again. Manual links are
    restored afterwards for channels that exist again.
"""

from __future__ import annotations

import csv
import io
import json
import math
import shutil
import sqlite3
import threading
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from typing import Callable

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from channels.models import Channel, Post
from categories.models import Category, ChannelCategory
from core.text import normalize_fa

BATCH_SIZE = 1000
SAMPLE_LIMIT = 10
REJECTED_SAMPLE_LIMIT = 20
FETCH_CHUNK = 500  # keeps "too many SQL variables" away on older SQLite builds
FIELD_SIZE_LIMIT = 100_000_000  # a single CSV cell may hold a long post text

POST_COLUMNS = ("شناسه", "متن", "بازدید", "زمان انتشار", "فورواردی")
POST_BLOCKS = {
    "پست آخر": Post.Kind.LATEST,
    "پست قبل ۲۴ ساعت": Post.Kind.OLDER,
}

REQUIRED_COLUMNS = [
    "شناسه کانال",
    "نام کانال",
    "بیو",
    "تعداد اعضا",
    "درصد بازدید",
    "وضعیت",
] + [
    f"{prefix} {number} {column}"
    for prefix in POST_BLOCKS
    for number in (1, 2, 3)
    for column in POST_COLUMNS
]

CHANNEL_WRITE_FIELDS = [
    "name",
    "bio",
    "members",
    "view_rate",
    "view_percent",
    "avg_views_old",
    "status",
    "extracted_at",
    "result_type",
    "note",
    "name_norm",
    "bio_norm",
]

_STATUS_MAP = {
    "کامل": Channel.Status.COMPLETE,
    "کم فعال": Channel.Status.LOW_ACTIVITY,
    "بدون داده": Channel.Status.NO_DATA,
    "موجود نیست": Channel.Status.NOT_FOUND,
}

_TRUE_VALUES = {"بله", "بلی", "آری", "درست", "true", "1", "yes", "y"}
_FALSE_VALUES = {"خیر", "نه", "false", "0", "no", "n"}

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_TEHRAN = dt_timezone(timedelta(hours=3, minutes=30))
_IMPORT_LOCK = threading.Lock()

ProgressCallback = Callable[["ImportReport", int, int], None]


class ImportValidationError(Exception):
    """Fatal problem with the file or its header (message is Persian)."""


class ImportBusyError(Exception):
    """Another import is already running in this process."""


class _RowError(Exception):
    """One broken row; the import continues with the next one."""


@dataclass
class ImportReport:
    path: str
    mode: str
    dry_run: bool
    total_rows: int = 0
    created: int = 0
    updated: int = 0
    skipped_older: int = 0
    rejected: int = 0
    posts_created: int = 0
    warnings: int = 0
    unknown_status: int = 0
    unknown_forward: int = 0
    manual_total: int = 0
    manual_restored: int = 0
    manual_missing: int = 0
    status_counts: Counter = field(default_factory=Counter)
    rejected_samples: list[dict] = field(default_factory=list)
    samples: list[dict] = field(default_factory=list)
    errors_file: str = ""
    database_backup: str = ""
    manual_backup: str = ""
    elapsed: float = 0.0

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "mode": self.mode,
            "dry_run": self.dry_run,
            "total_rows": self.total_rows,
            "created": self.created,
            "updated": self.updated,
            "skipped_older": self.skipped_older,
            "rejected": self.rejected,
            "posts_created": self.posts_created,
            "warnings": self.warnings,
            "unknown_status": self.unknown_status,
            "unknown_forward": self.unknown_forward,
            "manual_total": self.manual_total,
            "manual_restored": self.manual_restored,
            "manual_missing": self.manual_missing,
            "status_counts": dict(self.status_counts),
            "rejected_samples": self.rejected_samples,
            "samples": self.samples,
            "errors_file": self.errors_file,
            "database_backup": self.database_backup,
            "manual_backup": self.manual_backup,
            "elapsed": round(self.elapsed, 3),
        }


@dataclass
class _RowData:
    channel_id: str
    name: str
    bio: str
    members: int | None
    view_rate: float | None
    view_percent: float | None
    avg_views_old: float | None
    status: str
    extracted_at: datetime | None
    result_type: str
    note: str
    name_norm: str
    bio_norm: str
    posts: list[dict] = field(default_factory=list)


# --- Public API -------------------------------------------------------------


def import_channels(
    path: str | Path,
    *,
    mode: str = "upsert",
    dry_run: bool = False,
    progress: ProgressCallback | None = None,
) -> ImportReport:
    """Import a channel CSV and return a report. A dry-run writes nothing."""
    if mode not in {"upsert", "replace"}:
        raise ImportValidationError("حالت ایمپورت نامعتبر است؛ فقط upsert یا replace مجاز است.")
    path = Path(path)
    if not path.is_file():
        raise ImportValidationError(f"فایل پیدا نشد: {path}")

    report = ImportReport(path=str(path), mode=mode, dry_run=dry_run)
    started = time.perf_counter()

    if not _IMPORT_LOCK.acquire(blocking=False):
        raise ImportBusyError("یک ایمپورت دیگر در حال اجراست؛ لطفاً تا پایان آن صبر کنید.")

    error_log = _ErrorLog(enabled=not dry_run)
    total_bytes = path.stat().st_size
    manual_entries: list[dict] = []
    try:
        try:
            with _open_reader(path) as (reader, raw):
                _validate_header(reader.fieldnames)
                _safe_progress(progress, report, 0, total_bytes)

                if mode == "replace":
                    if dry_run:
                        report.manual_total = ChannelCategory.objects.filter(
                            source_type=ChannelCategory.SourceType.MANUAL
                        ).count()
                    else:
                        report.database_backup = _backup_database()
                        manual_entries, report.manual_backup = _snapshot_manual_categories()
                        report.manual_total = len(manual_entries)
                        _delete_all_channels()

                _run(reader, raw, report, mode, dry_run, progress, total_bytes, error_log)

                if mode == "replace" and not dry_run:
                    report.manual_restored, report.manual_missing = _restore_manual_categories(
                        manual_entries
                    )
        except (csv.Error, UnicodeDecodeError) as exc:
            # A malformed file must reach the UI/command as a clear Persian
            # error, not as a raw csv/decoding exception.
            raise ImportValidationError(f"خطا در خواندن فایل CSV: {exc}") from exc
    finally:
        _IMPORT_LOCK.release()
        report.errors_file = error_log.close()
        report.elapsed = time.perf_counter() - started

    _safe_progress(progress, report, total_bytes, total_bytes)
    return report


# --- Streaming loop ---------------------------------------------------------


def _run(reader, raw, report, mode, dry_run, progress, total_bytes, error_log) -> None:
    seen_ids: set[str] = set()
    chunk: list[tuple[int, _RowData]] = []
    row_number = 0

    for row in reader:
        row_number += 1
        if not row:
            continue
        report.total_rows += 1
        try:
            data = _clean_row(row, row_number, report, error_log)
        except _RowError as exc:
            _reject(report, error_log, row_number, _cell(row, "شناسه کانال"), str(exc))
            continue

        if data.channel_id in seen_ids:
            _reject(
                report,
                error_log,
                row_number,
                data.channel_id,
                "شناسه کانال تکراری در همین فایل؛ ردیف دوم نادیده گرفته شد.",
            )
            continue
        seen_ids.add(data.channel_id)
        chunk.append((row_number, data))

        if len(chunk) >= BATCH_SIZE:
            _process_chunk(chunk, report, mode, dry_run)
            chunk = []
            _safe_progress(progress, report, raw.tell(), total_bytes)

    if chunk:
        _process_chunk(chunk, report, mode, dry_run)
        _safe_progress(progress, report, raw.tell(), total_bytes)


def _process_chunk(chunk, report, mode, dry_run) -> None:
    if dry_run:
        _preview_chunk(chunk, report, mode)
    else:
        _write_chunk(chunk, report)


def _preview_chunk(chunk, report, mode) -> None:
    existing = _fetch_existing([data.channel_id for _, data in chunk])
    for row_number, data in chunk:
        report.status_counts[data.status] += 1
        current = existing.get(data.channel_id)
        if mode == "replace" or current is None:
            report.created += 1
            report.posts_created += len(data.posts)
        elif _is_older(current, data):
            report.skipped_older += 1
        else:
            report.updated += 1
            report.posts_created += len(data.posts)
        if len(report.samples) < SAMPLE_LIMIT:
            report.samples.append(_sample(row_number, data))


def _write_chunk(chunk, report) -> None:
    existing = _fetch_existing([data.channel_id for _, data in chunk])
    to_write: list[tuple[_RowData, Channel | None]] = []

    for _, data in chunk:
        report.status_counts[data.status] += 1
        current = existing.get(data.channel_id)
        if current is not None and _is_older(current, data):
            report.skipped_older += 1
            continue
        to_write.append((data, current))

    if not to_write:
        return

    with transaction.atomic():
        # One multi-row upsert per batch is far faster than bulk_update's
        # CASE expression on SQLite (≈10x on the 20k-row benchmark).
        payload = [_channel_from(data) for data, _ in to_write]
        Channel.objects.bulk_create(
            payload,
            batch_size=FETCH_CHUNK,
            update_conflicts=True,
            unique_fields=["channel_id"],
            update_fields=CHANNEL_WRITE_FIELDS,
        )
        report.created += sum(1 for _, current in to_write if current is None)
        report.updated += sum(1 for _, current in to_write if current is not None)

        # Post rows are replaced as a whole for every touched channel, so the
        # FTS triggers keep the search index in sync.
        channels = _fetch_existing([data.channel_id for data, _ in to_write])
        channel_ids = [channel.pk for channel in channels.values()]
        Post.objects.filter(channel_id__in=channel_ids).delete()

        posts = []
        for data, _ in to_write:
            channel = channels[data.channel_id]
            for item in data.posts:
                posts.append(
                    Post(
                        channel=channel,
                        post_id=item["post_id"],
                        text=item["text"],
                        text_norm=item["text_norm"],
                        views=item["views"],
                        published_at=item["published_at"],
                        is_forwarded=item["is_forwarded"],
                        kind=item["kind"],
                    )
                )
        Post.objects.bulk_create(posts, batch_size=FETCH_CHUNK)
        report.posts_created += len(posts)


# --- Row parsing ------------------------------------------------------------


def _clean_row(row, row_number, report, error_log) -> _RowData:
    raw_id = _cell(row, "شناسه کانال")
    channel_id = raw_id.strip()
    while channel_id.startswith("@"):
        channel_id = channel_id[1:].strip()
    if not channel_id:
        raise _RowError("شناسه کانال خالی است.")
    if len(channel_id) > Channel._meta.get_field("channel_id").max_length:
        raise _RowError(f"شناسه کانال بلندتر از حد مجاز است: {channel_id[:80]!r}")

    name = _cell(row, "نام کانال").strip()
    if len(name) > 255:
        _warn(report, error_log, row_number, channel_id, "نام کانال کوتاه شد (بیش از ۲۵۵ نویسه).")
        name = name[:255]

    members = _parse_int(_cell(row, "تعداد اعضا"), "تعداد اعضا")
    if members is not None and members < 0:
        raise _RowError("تعداد اعضا منفی است.")

    view_rate = _parse_float(_cell(row, "نرخ بازدید"), "نرخ بازدید")
    view_percent = _parse_float(_cell(row, "درصد بازدید"), "درصد بازدید")
    avg_views = _parse_float(_cell(row, "میانگین بازدید سه پست قدیمی"), "میانگین بازدید سه پست قدیمی")

    bio = _cell(row, "بیو")
    status = _parse_status(_cell(row, "وضعیت"), report)
    extracted_at = _parse_datetime(_cell(row, "زمان استخراج"), "زمان استخراج")
    result_type = _cell(row, "نوع نتیجه")[:64]
    note = _cell(row, "توضیحات")

    return _RowData(
        channel_id=channel_id,
        name=name,
        bio=bio,
        members=members,
        view_rate=view_rate,
        view_percent=view_percent,
        avg_views_old=avg_views,
        status=status,
        extracted_at=extracted_at,
        result_type=result_type,
        note=note,
        name_norm=normalize_fa(name),
        bio_norm=normalize_fa(bio),
        posts=_parse_posts(row, row_number, report, error_log, channel_id),
    )


def _parse_posts(row, row_number, report, error_log, channel_id) -> list[dict]:
    posts: list[dict] = []
    for prefix, kind in POST_BLOCKS.items():
        used_ids: set[str] = set()
        for number in (1, 2, 3):
            post_id = _cell(row, f"{prefix} {number} شناسه").strip()
            text = _cell(row, f"{prefix} {number} متن")
            views_raw = _cell(row, f"{prefix} {number} بازدید")
            time_raw = _cell(row, f"{prefix} {number} زمان انتشار")
            forward_raw = _cell(row, f"{prefix} {number} فورواردی")

            if not post_id:
                if text or views_raw or time_raw or forward_raw:
                    _warn(
                        report,
                        error_log,
                        row_number,
                        channel_id,
                        f"{prefix} {number}: پست بدون شناسه نادیده گرفته شد.",
                    )
                continue
            if len(post_id) > Post._meta.get_field("post_id").max_length:
                _warn(
                    report,
                    error_log,
                    row_number,
                    channel_id,
                    f"{prefix} {number}: شناسه پست بلندتر از حد مجاز؛ پست نادیده گرفته شد.",
                )
                continue
            if post_id in used_ids:
                _warn(
                    report,
                    error_log,
                    row_number,
                    channel_id,
                    f"{prefix} {number}: شناسه پست تکراری در همین بلوک؛ پست تکراری نادیده گرفته شد.",
                )
                continue
            used_ids.add(post_id)

            views = _parse_int(views_raw, f"{prefix} {number} بازدید") or 0
            if views < 0:
                raise _RowError(f"بازدید منفی در {prefix} {number}.")
            posts.append(
                {
                    "post_id": post_id,
                    "text": text,
                    "text_norm": normalize_fa(text),
                    "views": views,
                    "published_at": _parse_datetime(
                        time_raw, f"{prefix} {number} زمان انتشار"
                    ),
                    "is_forwarded": _parse_bool(forward_raw, report),
                    "kind": kind,
                }
            )
    return posts


def _parse_status(raw: str, report: ImportReport) -> str:
    code = _STATUS_MAP.get(normalize_fa(raw))
    if code is None:
        report.unknown_status += 1
        return Channel.Status.NO_DATA.value
    return code.value


def _parse_bool(raw: str, report: ImportReport) -> bool:
    key = normalize_fa(raw)
    if key in _TRUE_VALUES:
        return True
    if not key or key in _FALSE_VALUES:
        return False
    report.unknown_forward += 1
    return False


def _parse_number(raw: str) -> str | None:
    value = (raw or "").strip()
    if not value:
        return None
    value = value.translate(_DIGITS)
    for separator in (",", "٬", "\u066c", "\u200c", " ", "\u00a0"):
        value = value.replace(separator, "")
    value = value.replace("٫", ".").replace("\u066b", ".")
    return value


def _parse_int(raw: str, label: str) -> int | None:
    value = _parse_number(raw)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        pass
    try:
        number = float(value)
        if not number.is_integer():
            raise ValueError
        return int(number)
    except (ValueError, OverflowError):
        raise _RowError(f"عدد نامعتبر در «{label}»: {raw!r}") from None


def _parse_float(raw: str, label: str) -> float | None:
    value = _parse_number(raw)
    if value is None:
        return None
    try:
        number = float(value)
    except ValueError:
        raise _RowError(f"عدد نامعتبر در «{label}»: {raw!r}") from None
    if not math.isfinite(number):
        raise _RowError(f"عدد نامعتبر در «{label}»: {raw!r}")
    return number


def _parse_datetime(raw: str, label: str) -> datetime | None:
    value = (raw or "").strip()
    if not value:
        return None
    value = value.translate(_DIGITS)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise _RowError(f"زمان نامعتبر در «{label}»: {raw!r}") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_TEHRAN)
    return parsed


# --- Database helpers -------------------------------------------------------


def _channel_from(data: _RowData) -> Channel:
    channel = Channel(channel_id=data.channel_id)
    _apply_channel_fields(channel, data)
    return channel


def _apply_channel_fields(channel: Channel, data: _RowData) -> None:
    channel.name = data.name
    channel.bio = data.bio
    channel.members = data.members
    channel.view_rate = data.view_rate
    channel.view_percent = data.view_percent
    channel.avg_views_old = data.avg_views_old
    channel.status = data.status
    channel.extracted_at = data.extracted_at
    channel.result_type = data.result_type
    channel.note = data.note
    channel.name_norm = data.name_norm
    channel.bio_norm = data.bio_norm


def _fetch_existing(channel_ids: list[str]) -> dict[str, Channel]:
    result: dict[str, Channel] = {}
    for index in range(0, len(channel_ids), FETCH_CHUNK):
        part = channel_ids[index : index + FETCH_CHUNK]
        for channel in Channel.objects.filter(channel_id__in=part):
            result[channel.channel_id] = channel
    return result


def _is_older(current: Channel, data: _RowData) -> bool:
    return bool(
        current.extracted_at and data.extracted_at and current.extracted_at > data.extracted_at
    )


def _sample(row_number: int, data: _RowData) -> dict:
    try:
        status_label = Channel.Status(data.status).label
    except ValueError:
        status_label = data.status
    return {
        "row": row_number,
        "channel_id": data.channel_id,
        "name": data.name,
        "status": data.status,
        "status_label": status_label,
        "members": data.members,
        "view_percent": data.view_percent,
        "posts": len(data.posts),
    }


# --- Replace mode helpers ---------------------------------------------------


def _backup_database() -> str:
    """Copy the SQLite database into backups/ (WAL included via backup API)."""
    backups = Path(settings.BACKUPS_DIR)
    backups.mkdir(parents=True, exist_ok=True)
    stamp = timezone.localtime().strftime("%Y%m%d_%H%M%S")
    target = backups / f"db_{stamp}.sqlite3"
    counter = 1
    while target.exists():
        target = backups / f"db_{stamp}_{counter}.sqlite3"
        counter += 1

    connection.ensure_connection()
    source = connection.connection
    try:
        destination = sqlite3.connect(str(target))
        try:
            with destination:
                source.backup(destination)
        finally:
            destination.close()
    except (sqlite3.Error, AttributeError):
        try:
            with connection.cursor() as cursor:
                cursor.execute("VACUUM INTO %s", [str(target)])
        except DatabaseError:
            shutil.copy2(settings.DATABASES["default"]["NAME"], target)
    return str(target)


def _snapshot_manual_categories() -> tuple[list[dict], str]:
    entries = list(
        ChannelCategory.objects.filter(
            source_type=ChannelCategory.SourceType.MANUAL
        ).values("channel__channel_id", "category_id", "score", "source", "source_type")
    )
    backups = Path(settings.BACKUPS_DIR)
    backups.mkdir(parents=True, exist_ok=True)
    stamp = timezone.localtime().strftime("%Y%m%d_%H%M%S")
    target = backups / f"manual_categories_{stamp}.json"
    counter = 1
    while target.exists():
        target = backups / f"manual_categories_{stamp}_{counter}.json"
        counter += 1
    target.write_text(
        json.dumps(
            {"created_at": timezone.now().isoformat(), "entries": entries},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return entries, str(target)


def _delete_in_batches(model) -> None:
    """Delete a whole table in small primary-key windows.

    ``QuerySet.delete()`` materialises every object it deletes — including the
    long post texts — so a single delete over the full table would load the
    whole database into memory. Small windows keep memory flat and still fire
    the FTS5 triggers row by row.
    """
    while True:
        ids = list(
            model.objects.order_by("pk").values_list("pk", flat=True)[:FETCH_CHUNK]
        )
        if not ids:
            return
        model.objects.filter(pk__in=ids).delete()


def _delete_all_channels() -> None:
    _delete_in_batches(Post)
    _delete_in_batches(ChannelCategory)
    _delete_in_batches(Channel)


def _restore_manual_categories(entries: list[dict]) -> tuple[int, int]:
    if not entries:
        return 0, 0
    channel_ids = [entry["channel__channel_id"] for entry in entries]
    channels = _fetch_existing(channel_ids)
    category_ids = set(Category.objects.values_list("id", flat=True))

    to_create = []
    missing = 0
    for entry in entries:
        channel = channels.get(entry["channel__channel_id"])
        if channel is None or entry["category_id"] not in category_ids:
            missing += 1
            continue
        to_create.append(
            ChannelCategory(
                channel=channel,
                category_id=entry["category_id"],
                score=entry["score"],
                source=entry["source"],
                source_type=ChannelCategory.SourceType.MANUAL,
            )
        )
    if to_create:
        ChannelCategory.objects.bulk_create(
            to_create, ignore_conflicts=True, batch_size=FETCH_CHUNK
        )
    return len(to_create), missing


# --- Small helpers ----------------------------------------------------------


@contextmanager
def _open_reader(path: Path):
    try:
        csv.field_size_limit(FIELD_SIZE_LIMIT)
    except OverflowError:
        csv.field_size_limit(2_000_000_000)
    with path.open("rb") as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
        try:
            yield csv.DictReader(text), raw
        finally:
            text.close()


def _validate_header(fieldnames) -> None:
    if not fieldnames:
        raise ImportValidationError("فایل CSV خالی است یا سطر هدر ندارد.")
    missing = [column for column in REQUIRED_COLUMNS if column not in fieldnames]
    if missing:
        raise ImportValidationError(
            "ستون‌های ضروری در فایل نیستند: " + "، ".join(missing)
        )


def _cell(row: dict, name: str) -> str:
    value = row.get(name)
    return value.strip() if isinstance(value, str) else ""


def _reject(report, error_log, row_number, channel_id, reason) -> None:
    report.rejected += 1
    if len(report.rejected_samples) < REJECTED_SAMPLE_LIMIT:
        report.rejected_samples.append(
            {"row": row_number, "channel_id": channel_id, "reason": reason}
        )
    error_log.add(row_number, channel_id, "error", reason)


def _warn(report, error_log, row_number, channel_id, reason) -> None:
    report.warnings += 1
    error_log.add(row_number, channel_id, "warning", reason)


def _safe_progress(progress, report, processed: int, total: int) -> None:
    if progress is None:
        return
    try:
        progress(report, processed, total)
    except Exception:  # a broken UI callback must not stop the import
        pass


class _ErrorLog:
    """Lazily writes rejected rows to logs/import_errors_<timestamp>.csv."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self.path: Path | None = None
        self.rows = 0
        self._handle = None
        self._writer = None

    def add(self, row_number: int, channel_id: str, severity: str, reason: str) -> None:
        if not self.enabled:
            return
        if self._writer is None:
            logs = Path(settings.LOGS_DIR)
            logs.mkdir(parents=True, exist_ok=True)
            stamp = timezone.localtime().strftime("%Y%m%d_%H%M%S_%f")
            self.path = logs / f"import_errors_{stamp}.csv"
            self._handle = self.path.open("w", encoding="utf-8-sig", newline="")
            self._writer = csv.writer(self._handle)
            self._writer.writerow(["row_number", "channel_id", "severity", "reason"])
        self._writer.writerow([row_number, channel_id, severity, reason])
        self.rows += 1

    def close(self) -> str:
        if self._handle is not None:
            self._handle.close()
            self._handle = None
        if self.path is not None and self.rows:
            return str(self.path)
        if self.path is not None:
            try:
                self.path.unlink()
            except OSError:
                pass
        return ""
