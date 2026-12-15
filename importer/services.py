"""Streaming, mapping-driven import for channels and posts.

The writer is independent from the file format: it receives headers plus an
iterator of rows from :mod:`importer.readers`, and a mapping produced by
:mod:`importer.mapping`.  CSV and Excel therefore share exactly the same
validation, conversion and upsert logic.

Modes
-----
``upsert``
    Existing channels are updated in place. When the stored ``extracted_at``
    is newer than the incoming row, the row is skipped (``skipped_older``).
``replace``
    The database is backed up, manual category links are snapshotted, all
    channels are deleted and the file is imported again.
"""

from __future__ import annotations

import csv
import io
import json
import math
import threading
import time
from collections import Counter
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from typing import Callable

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from channels.availability import invalidate_availability
from channels.fts import deferred_fts_sync
from channels.models import Channel, Post
from categories.models import Category, ChannelCategory
from core.text import normalize_fa

from .backups import check_disk_space, create_backup
from .field_specs import (
    DATA_CHANNELS,
    all_expected_headers,
    missing_required,
)
from .mapping import build_mapping, guess_percent_unit, sanitize_mapping
from .readers import (
    ReaderError,
    describe,
    headers_of,
    iter_rows,
)
from . import readers as _readers

BATCH_SIZE = 2000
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
    "تعداد اعضا",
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

_TRUE_VALUES = {"بله", "بلی", "آری", "درست", "true", "1", "yes", "y", "on"}
_FALSE_VALUES = {"خیر", "نه", "false", "0", "no", "n", "off"}

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_TEHRAN = dt_timezone(timedelta(hours=3, minutes=30))
_IMPORT_LOCK = threading.Lock()

ProgressCallback = Callable[["ImportReport", int, int], None]


class ImportValidationError(Exception):
    """Fatal problem with the file or its mapping (message is Persian)."""


class ImportBusyError(Exception):
    """Another import is already running in this process."""


class _RowError(Exception):
    """One broken row; the import continues with the next one."""


@dataclass
class ImportReport:
    path: str
    mode: str
    dry_run: bool
    data_type: str = DATA_CHANNELS
    total_rows: int = 0
    created: int = 0
    updated: int = 0
    skipped_older: int = 0
    rejected: int = 0
    posts_created: int = 0
    warnings: int = 0
    unknown_status: int = 0
    unknown_forward: int = 0
    invalid_dates: int = 0
    view_percent_computed: int = 0
    auto_post_ids: int = 0
    posts_capped: int = 0
    posts_over_cap: int = 0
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
    mapping: dict = field(default_factory=dict)
    post_blocks: int = 0

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "mode": self.mode,
            "dry_run": self.dry_run,
            "data_type": self.data_type,
            "total_rows": self.total_rows,
            "created": self.created,
            "updated": self.updated,
            "skipped_older": self.skipped_older,
            "rejected": self.rejected,
            "posts_created": self.posts_created,
            "warnings": self.warnings,
            "unknown_status": self.unknown_status,
            "unknown_forward": self.unknown_forward,
            "invalid_dates": self.invalid_dates,
            "view_percent_computed": self.view_percent_computed,
            "auto_post_ids": self.auto_post_ids,
            "posts_capped": self.posts_capped,
            "posts_over_cap": self.posts_over_cap,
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
            "mapping": self.mapping,
            "post_blocks": self.post_blocks,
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
    view_percent_computed: bool = False


@dataclass
class _PreparedBlock:
    key: str
    label: str
    kind: str
    position: int
    enabled: bool
    fields: dict[str, int]


@dataclass
class _PreparedMapping:
    headers: list[str]
    fields: dict[str, int]
    blocks: list[_PreparedBlock]
    percent_unit: str
    status_default: str
    raw: dict


# --- Public API -------------------------------------------------------------


def import_channels(
    path: str | Path,
    *,
    mode: str = "upsert",
    dry_run: bool = False,
    progress: ProgressCallback | None = None,
    mapping: dict | None = None,
    source: dict | None = None,
    data_type: str = DATA_CHANNELS,
) -> ImportReport:
    """Import a channel file and return a report. A dry-run writes nothing."""
    if mode not in {"upsert", "replace"}:
        raise ImportValidationError("حالت ایمپورت نامعتبر است؛ فقط upsert یا replace مجاز است.")
    path = Path(path)
    if not path.is_file():
        raise ImportValidationError(f"فایل پیدا نشد: {path}")

    report = ImportReport(
        path=str(path), mode=mode, dry_run=dry_run, data_type=data_type
    )
    started = time.perf_counter()

    if not _IMPORT_LOCK.acquire(blocking=False):
        raise ImportBusyError("یک ایمپورت دیگر در حال اجراست؛ لطفاً تا پایان آن صبر کنید.")

    error_log = _ErrorLog(enabled=not dry_run)
    total_bytes = path.stat().st_size
    manual_entries: list[dict] = []
    _readers.FIELD_SIZE_LIMIT = FIELD_SIZE_LIMIT
    try:
        try:
            info = describe(
                path,
                encoding=(source or {}).get("encoding", ""),
                delimiter=(source or {}).get("delimiter", ""),
                sheet=(source or {}).get("sheet", ""),
                header_row=(source or {}).get("header_row", 1),
                expected_headers=all_expected_headers(DATA_CHANNELS),
            )
            headers = headers_of(info)
            resolved = _resolve_mapping(headers, mapping, info.preview)
            report.mapping = resolved
            prepared = _prepare_mapping(headers, resolved)
            report.post_blocks = len(prepared.blocks)
            _safe_progress(progress, report, 0, total_bytes)

            fts_sync = nullcontext(False) if dry_run else deferred_fts_sync()
            with _bulk_pragmas():
                with fts_sync:
                    if mode == "replace":
                        if dry_run:
                            report.manual_total = ChannelCategory.objects.filter(
                                source_type=ChannelCategory.SourceType.MANUAL
                            ).count()
                        else:
                            ok, message = check_disk_space(path)
                            if not ok:
                                raise ImportValidationError(message)
                            report.database_backup = _backup_database()
                            manual_entries, report.manual_backup = (
                                _snapshot_manual_categories()
                            )
                            report.manual_total = len(manual_entries)
                            _delete_all_channels()

                    _run(
                        path,
                        source or info.to_source(),
                        prepared,
                        report,
                        mode,
                        dry_run,
                        progress,
                        total_bytes,
                        error_log,
                        total_estimate=_estimate_rows(info, total_bytes),
                    )

                    if mode == "replace" and not dry_run:
                        report.manual_restored, report.manual_missing = (
                            _restore_manual_categories(manual_entries)
                        )
        except ReaderError as exc:
            raise ImportValidationError(str(exc)) from exc
        except (csv.Error, UnicodeDecodeError) as exc:
            raise ImportValidationError(f"خطا در خواندن فایل CSV: {exc}") from exc
    finally:
        _IMPORT_LOCK.release()
        report.errors_file = error_log.close()
        report.elapsed = time.perf_counter() - started

    if not dry_run:
        invalidate_availability()
    _safe_progress(progress, report, total_bytes, total_bytes)
    return report


def build_channel_mapping(
    path: str | Path,
    *,
    source: dict | None = None,
    mapping: dict | None = None,
) -> tuple[dict, list[str], dict]:
    """Return ``(mapping, headers, info)`` for the mapping page or a command."""
    info = describe(
        Path(path),
        encoding=(source or {}).get("encoding", ""),
        delimiter=(source or {}).get("delimiter", ""),
        sheet=(source or {}).get("sheet", ""),
        header_row=(source or {}).get("header_row", 1),
        expected_headers=all_expected_headers(DATA_CHANNELS),
    )
    headers = headers_of(info)
    resolved = _resolve_mapping(headers, mapping, info.preview)
    return resolved, headers, info.to_source()


# --- Mapping preparation ----------------------------------------------------


def _resolve_mapping(headers: list[str], mapping: dict | None, preview) -> dict:
    if mapping:
        resolved = sanitize_mapping(mapping, headers, DATA_CHANNELS)
    else:
        resolved = build_mapping(headers, DATA_CHANNELS)
    if resolved.get("percent_unit", "auto") == "auto":
        column = (resolved.get("fields") or {}).get("view_percent")
        values = []
        if column:
            try:
                index = headers.index(column)
            except ValueError:
                index = -1
            if index >= 0:
                values = [row[index] for _number, row in preview if index < len(row)]
        resolved["percent_unit"] = guess_percent_unit(values)
    missing = missing_required(resolved, DATA_CHANNELS)
    if missing:
        raise ImportValidationError(
            "ستون‌های ضروری نگاشت نشده‌اند: " + "، ".join(missing)
        )
    return resolved


def _prepare_mapping(headers: list[str], mapping: dict) -> _PreparedMapping:
    index_by_header: dict[str, int] = {}
    for index, header in enumerate(headers):
        index_by_header.setdefault(header, index)

    fields: dict[str, int] = {}
    for key, header in (mapping.get("fields") or {}).items():
        if header in index_by_header:
            fields[key] = index_by_header[header]

    blocks: list[_PreparedBlock] = []
    for block in mapping.get("post_blocks") or []:
        block_fields = {}
        for key, header in (block.get("fields") or {}).items():
            if header in index_by_header:
                block_fields[key] = index_by_header[header]
        if not block_fields:
            continue
        blocks.append(
            _PreparedBlock(
                key=str(block.get("key") or f"{block.get('kind')}:{block.get('position')}"),
                label=str(block.get("label") or block.get("group") or "پست"),
                kind=str(block.get("kind") or "other"),
                position=int(block.get("position") or 1),
                enabled=bool(block.get("enabled", True)),
                fields=block_fields,
            )
        )

    percent_unit = mapping.get("percent_unit", "percent")
    if percent_unit not in {"percent", "ratio"}:
        percent_unit = "percent"
    status_default = mapping.get("status_default") or Channel.Status.COMPLETE.value
    if status_default not in Channel.Status.values:
        status_default = Channel.Status.COMPLETE.value
    return _PreparedMapping(
        headers=headers,
        fields=fields,
        blocks=blocks,
        percent_unit=percent_unit,
        status_default=status_default,
        raw=mapping,
    )


# --- Streaming loop ---------------------------------------------------------


def _run(
    path: Path,
    source: dict,
    prepared: _PreparedMapping,
    report,
    mode,
    dry_run,
    progress,
    total_bytes,
    error_log,
    total_estimate: int = 0,
) -> None:
    seen_ids: set[str] = set()
    chunk: list[tuple[int, _RowData]] = []
    rows = iter_rows(
        path,
        encoding=source.get("encoding", ""),
        delimiter=source.get("delimiter", ""),
        sheet=source.get("sheet", ""),
        header_row=source.get("header_row", 1),
    )
    try:
        for row_number, row in rows:
            if not row or not any(_text(value) for value in row):
                continue
            report.total_rows += 1
            try:
                data = _clean_row(row, row_number, report, error_log, prepared)
            except _RowError as exc:
                raw_id = _text(_cell(row, prepared.fields.get("channel_id")))
                _reject(report, error_log, row_number, raw_id, str(exc))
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
                _safe_progress(
                    progress, report, report.total_rows, total_estimate
                )

        if chunk:
            _process_chunk(chunk, report, mode, dry_run)
    finally:
        rows.close()


def _estimate_rows(info, total_bytes: int) -> int:
    """Approximate row count for progress (exact for XLSX, sampled for CSV)."""
    if getattr(info, "total_rows", None):
        return int(info.total_rows)
    preview = getattr(info, "preview", None) or []
    if not preview or not total_bytes:
        return 0
    sizes = []
    for _number, row in preview[:20]:
        text = ",".join(_text(value) for value in row)
        sizes.append(len(text.encode("utf-8")) + 1)
    average = sum(sizes) / len(sizes) if sizes else 0
    return max(1, int(total_bytes / average)) if average else 0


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

        # Post rows are replaced as a whole for every touched channel. Post
        # FTS triggers are paused for the whole import and the index is
        # rebuilt once at the end (much faster than per-row trigram updates).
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
                        position=item["position"],
                    )
                )
        Post.objects.bulk_create(posts, batch_size=FETCH_CHUNK)
        report.posts_created += len(posts)


@contextmanager
def _bulk_pragmas():
    """Speed up large imports without changing durability of normal requests."""
    if connection.vendor != "sqlite" or connection.in_atomic_block:
        yield
        return
    saved: dict[str, int] = {}
    try:
        with connection.cursor() as cursor:
            for name in ("synchronous", "cache_size", "temp_store"):
                cursor.execute(f"PRAGMA {name}")
                saved[name] = int(cursor.fetchone()[0])
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA cache_size=-65536")
            cursor.execute("PRAGMA temp_store=MEMORY")
        yield
    finally:
        if saved:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"PRAGMA synchronous={saved.get('synchronous', 2)}"
                )
                cursor.execute(
                    f"PRAGMA cache_size={saved.get('cache_size', -2000)}"
                )
                cursor.execute(
                    f"PRAGMA temp_store={saved.get('temp_store', 0)}"
                )


# --- Row parsing ------------------------------------------------------------


def _clean_row(row, row_number, report, error_log, prepared: _PreparedMapping) -> _RowData:
    raw_id = _text(_cell(row, prepared.fields.get("channel_id")))
    channel_id = raw_id.strip()
    while channel_id.startswith("@"):
        channel_id = channel_id[1:].strip()
    if not channel_id:
        raise _RowError("شناسه کانال خالی است.")
    if len(channel_id) > Channel._meta.get_field("channel_id").max_length:
        raise _RowError(f"شناسه کانال بلندتر از حد مجاز است: {channel_id[:80]!r}")

    name = _text(_cell(row, prepared.fields.get("name"))).strip()
    if len(name) > 255:
        _warn(report, error_log, row_number, channel_id, "نام کانال کوتاه شد (بیش از ۲۵۵ نویسه).")
        name = name[:255]

    members = _parse_int_any(
        _cell(row, prepared.fields.get("members")), "تعداد اعضا"
    )
    if members is not None and members < 0:
        raise _RowError("تعداد اعضا منفی است.")

    view_rate = _parse_float_any(
        _cell(row, prepared.fields.get("view_rate")), "نرخ بازدید"
    )
    view_percent = _parse_float_any(
        _cell(row, prepared.fields.get("view_percent")), "درصد بازدید"
    )
    avg_views = _parse_float_any(
        _cell(row, prepared.fields.get("avg_views_old")),
        "میانگین بازدید سه پست قدیمی",
    )

    computed = False
    if view_percent is not None and prepared.percent_unit == "ratio":
        view_percent = view_percent * 100.0
    if view_percent is None and avg_views is not None and members:
        view_percent = avg_views * 100.0 / members
        computed = True
        report.view_percent_computed += 1
    if view_rate is None and avg_views is not None and members:
        view_rate = avg_views / members
    elif view_rate is None and view_percent is not None:
        view_rate = view_percent / 100.0

    bio = _text(_cell(row, prepared.fields.get("bio")))
    if "status" in prepared.fields:
        status = _parse_status(_cell(row, prepared.fields.get("status")), report)
    else:
        status = prepared.status_default

    extracted_at = _parse_datetime_lenient(
        _cell(row, prepared.fields.get("extracted_at")),
        "زمان استخراج",
        report,
        error_log,
        row_number,
        channel_id,
    )
    result_type = _text(_cell(row, prepared.fields.get("result_type")))[:64]
    note = _text(_cell(row, prepared.fields.get("note")))

    posts = _parse_posts(
        row, row_number, report, error_log, channel_id, prepared
    )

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
        posts=posts,
        view_percent_computed=computed,
    )


def _parse_posts(row, row_number, report, error_log, channel_id, prepared) -> list[dict]:
    posts: list[dict] = []
    used: set[tuple[str, str]] = set()
    cap = int(getattr(settings, "IMPORT_MAX_POSTS_PER_CHANNEL", 50) or 50)
    capped = False

    for block in prepared.blocks:
        if not block.enabled:
            continue
        post_id = _text(_cell(row, block.fields.get("id"))).strip()
        text = _text(_cell(row, block.fields.get("text")))
        views_raw = _cell(row, block.fields.get("views"))
        time_raw = _cell(row, block.fields.get("published_at"))
        forward_raw = _cell(row, block.fields.get("forwarded"))

        if not any(
            (
                post_id,
                text,
                _text(views_raw),
                _text(time_raw),
                _text(forward_raw),
            )
        ):
            continue

        if not post_id:
            post_id = f"auto-{block.key}"[:64]
            report.auto_post_ids += 1
        if len(post_id) > Post._meta.get_field("post_id").max_length:
            _warn(
                report,
                error_log,
                row_number,
                channel_id,
                f"{block.label}: شناسه پست بلندتر از حد مجاز؛ پست نادیده گرفته شد.",
            )
            continue

        key = (post_id, block.kind)
        if key in used:
            _warn(
                report,
                error_log,
                row_number,
                channel_id,
                f"{block.label}: شناسه پست تکراری در همین گروه؛ پست تکراری نادیده گرفته شد.",
            )
            continue
        used.add(key)

        if len(posts) >= cap:
            report.posts_capped += 1
            report.posts_over_cap += 1
            capped = True
            continue

        views = _parse_int_any(views_raw, f"{block.label} بازدید") or 0
        if views < 0:
            _warn(
                report,
                error_log,
                row_number,
                channel_id,
                f"{block.label}: بازدید منفی بود و صفر ثبت شد.",
            )
            views = 0
        published = _parse_datetime_lenient(
            time_raw,
            f"{block.label} زمان انتشار",
            report,
            error_log,
            row_number,
            channel_id,
        )
        posts.append(
            {
                "post_id": post_id,
                "text": text,
                "text_norm": normalize_fa(text),
                "views": views,
                "published_at": published,
                "is_forwarded": _parse_bool_any(forward_raw, report),
                "kind": block.kind,
                "position": block.position,
            }
        )

    if capped:
        _warn(
            report,
            error_log,
            row_number,
            channel_id,
            f"بیش از سقف {cap} پست در این ردیف بود؛ پست‌های اضافه نادیده گرفته شدند.",
        )
    return posts


def _parse_status(raw, report: ImportReport) -> str:
    text = _text(raw)
    code = _STATUS_MAP.get(normalize_fa(text))
    if code is None:
        report.unknown_status += 1
        return Channel.Status.NO_DATA.value
    return code.value


def _parse_bool_any(raw, report: ImportReport) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return bool(raw)
    key = normalize_fa(_text(raw))
    if key in _TRUE_VALUES:
        return True
    if not key or key in _FALSE_VALUES:
        return False
    report.unknown_forward += 1
    return False


def _parse_number(raw) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return str(raw)
    if isinstance(raw, float):
        if not math.isfinite(raw):
            return None
        return _float_text(raw)
    value = str(raw).strip()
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


def _parse_int_any(raw, label: str) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            raise _RowError(f"عدد نامعتبر در «{label}»: {raw!r}")
        return int(raw)
    return _parse_int(_text(raw), label)


def _parse_float_any(raw, label: str) -> float | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        number = float(raw)
        if not math.isfinite(number):
            raise _RowError(f"عدد نامعتبر در «{label}»: {raw!r}")
        return number
    return _parse_float(_text(raw), label)


def _parse_datetime(raw: str, label: str) -> datetime | None:
    """Strict parser kept for callers that expect an exception."""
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


def _parse_datetime_lenient(
    raw, label, report, error_log, row_number, channel_id
) -> datetime | None:
    """Excel datetimes and ISO strings are accepted; invalid values stay empty."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=_TEHRAN)
    if isinstance(raw, date):
        return datetime(raw.year, raw.month, raw.day, tzinfo=_TEHRAN)
    value = _text(raw).strip()
    if not value:
        return None
    value = value.translate(_DIGITS)
    parsed = None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        for pattern in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S"):
            try:
                parsed = datetime.strptime(value, pattern)
                break
            except ValueError:
                continue
    if parsed is None:
        report.invalid_dates += 1
        _warn(
            report,
            error_log,
            row_number,
            channel_id,
            f"زمان نامعتبر در «{label}»: {value!r} — خالی ثبت شد.",
        )
        return None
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
        "view_percent_computed": data.view_percent_computed,
        "posts": len(data.posts),
    }


# --- Replace mode helpers ---------------------------------------------------


def _backup_database() -> str:
    """Create a safe automatic database backup (retention applied)."""
    return str(create_backup(manual=False).path)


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
    """Delete a whole table in small primary-key windows."""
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
    invalidate_availability()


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
    """Compatibility helper retained for callers/tests of the old API."""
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


def _cell(row, index) -> object:
    if index is None or index < 0 or index >= len(row):
        return None
    return row[index]


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return "بله" if value else "خیر"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        return _float_text(value)
    return str(value)


def _float_text(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    text = format(value, "f").rstrip("0").rstrip(".")
    return text or "0"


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
