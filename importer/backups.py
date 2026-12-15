"""Safe SQLite backups, retention, disk checks and restore helpers.

All database snapshots are made with SQLite's online backup API (with a
``VACUUM INTO`` fallback), never by copying the live ``db.sqlite3`` file while
the server may be writing to it.

File naming
-----------
``db_auto_<stamp>.sqlite3``
    Created automatically before a destructive import (or by the panel).
    Only these are subject to the retention policy.
``db_manual_<stamp>.sqlite3``
    Created by the user (or by restore/update safety steps). Never deleted
    automatically.
``manual_categories_<stamp>.json``
    Category snapshot written by replace-import; not a database backup.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone as dt_timezone
from pathlib import Path

from django.conf import settings
from django.db import DatabaseError, connection
from django.utils import timezone

from core.formatting import format_fa_number, format_jalali_datetime

AUTO_PREFIX = "db_auto_"
MANUAL_PREFIX = "db_manual_"
LEGACY_PREFIX = "db_"
BACKUP_SUFFIX = ".sqlite3"


@dataclass(frozen=True)
class BackupInfo:
    path: Path
    name: str
    size: int
    modified_at: datetime
    kind: str

    @property
    def kind_label(self) -> str:
        return "دستی" if self.kind == "manual" else "خودکار"

    @property
    def size_mb(self) -> float:
        return round(self.size / 1_048_576, 2)

    @property
    def modified_label(self) -> str:
        return format_jalali_datetime(timezone.localtime(self.modified_at))


def backups_dir() -> Path:
    return Path(settings.BACKUPS_DIR)


def backup_retention() -> int:
    return max(1, int(getattr(settings, "BACKUP_RETENTION", 3)))


def backup_size_cap() -> int:
    return int(getattr(settings, "BACKUP_SIZE_WARNING_BYTES", 5 * 1024**3))


def _classify(name: str) -> str | None:
    if not name.endswith(BACKUP_SUFFIX):
        return None
    if name.startswith(MANUAL_PREFIX):
        return "manual"
    if name.startswith(AUTO_PREFIX):
        return "auto"
    # Backups written before the auto/manual suffix existed were automatic.
    if name.startswith(LEGACY_PREFIX):
        return "auto"
    return None


def _info(path: Path, kind: str) -> BackupInfo:
    stat = path.stat()
    return BackupInfo(
        path=path,
        name=path.name,
        size=stat.st_size,
        modified_at=datetime.fromtimestamp(stat.st_mtime, tz=dt_timezone.utc),
        kind=kind,
    )


def list_backups() -> list[BackupInfo]:
    """All database backup files, newest first."""
    directory = backups_dir()
    if not directory.is_dir():
        return []
    items: list[BackupInfo] = []
    for path in directory.iterdir():
        kind = _classify(path.name)
        if kind is None or not path.is_file():
            continue
        try:
            items.append(_info(path, kind))
        except OSError:
            continue
    items.sort(key=lambda item: item.modified_at, reverse=True)
    return items


def backups_total_size() -> int:
    """Total size of every file inside the backups folder (bytes)."""
    directory = backups_dir()
    if not directory.is_dir():
        return 0
    total = 0
    for path in directory.rglob("*"):
        if path.is_file():
            try:
                total += path.stat().st_size
            except OSError:
                continue
    return total


def size_warning() -> tuple[bool, int, int]:
    """Return ``(is_over_cap, total_bytes, cap_bytes)`` for the page banner."""
    cap = backup_size_cap()
    total = backups_total_size()
    return total > cap, total, cap


def is_backup_path(path: Path) -> bool:
    """True only for a real database backup inside the backups folder."""
    try:
        path = Path(path).resolve()
        directory = backups_dir().resolve()
    except OSError:
        return False
    return (
        path.is_file()
        and path.parent == directory
        and _classify(path.name) is not None
    )


def _unique_target(prefix: str) -> Path:
    directory = backups_dir()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = timezone.localtime().strftime("%Y%m%d_%H%M%S")
    target = directory / f"{prefix}{stamp}{BACKUP_SUFFIX}"
    counter = 1
    while target.exists():
        target = directory / f"{prefix}{stamp}_{counter}{BACKUP_SUFFIX}"
        counter += 1
    return target


def _copy_sqlite(source: Path, destination: Path) -> None:
    """Copy a SQLite database through the backup API (consistent snapshot)."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_connection = sqlite3.connect(str(source))
    try:
        destination_connection = sqlite3.connect(str(destination))
        try:
            with destination_connection:
                source_connection.backup(destination_connection)
        finally:
            destination_connection.close()
    finally:
        source_connection.close()


def _snapshot_live_database(destination: Path) -> None:
    """Snapshot Django's database into ``destination`` safely.

    A separate SQLite connection is used for file databases, because backing
    up the live connection while a transaction is open can block. In-memory
    test databases fall back to the live connection.
    """
    database = str(connection.settings_dict.get("NAME") or "")
    in_memory = database in {"", ":memory:"} or "mode=memory" in database

    if not in_memory:
        try:
            source_connection = sqlite3.connect(database, timeout=5)
            try:
                destination_connection = sqlite3.connect(str(destination))
                try:
                    with destination_connection:
                        source_connection.backup(destination_connection)
                finally:
                    destination_connection.close()
            finally:
                source_connection.close()
            return
        except (sqlite3.Error, OSError):
            try:
                destination.unlink()
            except OSError:
                pass

    connection.ensure_connection()
    source = connection.connection
    try:
        destination_connection = sqlite3.connect(str(destination))
        try:
            with destination_connection:
                source.backup(destination_connection)
        finally:
            destination_connection.close()
        return
    except (sqlite3.Error, AttributeError):
        pass

    try:
        with connection.cursor() as cursor:
            cursor.execute("VACUUM INTO %s", [str(destination)])
    except DatabaseError as exc:
        try:
            destination.unlink()
        except OSError:
            pass
        raise RuntimeError(
            "تهیه بکاپ امن از دیتابیس ممکن نشد. لطفاً دوباره تلاش کنید."
        ) from exc


def create_backup(*, manual: bool = False) -> BackupInfo:
    """Create a database backup and, for automatic ones, apply retention."""
    prefix = MANUAL_PREFIX if manual else AUTO_PREFIX
    target = _unique_target(prefix)
    _snapshot_live_database(target)
    if not manual:
        apply_retention()
    return _info(target, "manual" if manual else "auto")


def apply_retention(keep: int | None = None) -> list[Path]:
    """Delete the oldest automatic backups, keeping the newest ``keep``.

    Manual backups are never touched. Returns the deleted paths.
    """
    keep = backup_retention() if keep is None else max(1, int(keep))
    automatic = [item for item in list_backups() if item.kind == "auto"]
    deleted: list[Path] = []
    for item in automatic[keep:]:
        try:
            item.path.unlink()
            deleted.append(item.path)
        except OSError:
            continue
    return deleted


def delete_backup(path: Path | str) -> None:
    """Delete one backup after validating that it lives in backups/."""
    candidate = Path(path)
    if not is_backup_path(candidate):
        raise ValueError("این فایل یک بکاپ معتبر داخل پوشه backups نیست.")
    candidate.unlink()


def restore_backup(
    source: Path | str, target: Path | str | None = None
) -> Path:
    """Replace ``target`` (the live DB) with ``source`` atomically.

    The caller is responsible for taking a safety backup first. Any stale WAL
    and SHM files next to the target are removed so SQLite starts clean.
    """
    source = Path(source)
    if not is_backup_path(source):
        raise ValueError("فایل بکاپ انتخاب‌شده معتبر نیست.")
    target = Path(target or settings.DATABASES["default"]["NAME"]).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    connection.close()
    temp = target.with_name(target.name + ".restore_tmp")
    if temp.exists():
        temp.unlink()
    _copy_sqlite(source, temp)
    for suffix in ("-wal", "-shm"):
        stale = Path(str(target) + suffix)
        try:
            stale.unlink()
        except FileNotFoundError:
            pass
    os.replace(temp, target)
    return target


def _format_size(value: int) -> str:
    if value >= 1_048_576:
        return f"{format_fa_number(value / 1_048_576, 0)} مگابایت"
    if value >= 1024:
        return f"{format_fa_number(value / 1024, 0)} کیلوبایت"
    return f"{format_fa_number(value, 0)} بایت"


def check_disk_space(csv_path: Path | str) -> tuple[bool, str]:
    """Check for roughly ``IMPORT_DISK_SPACE_FACTOR`` times the CSV size free."""
    path = Path(csv_path)
    try:
        size = path.stat().st_size
    except OSError:
        return True, ""
    factor = max(1, int(getattr(settings, "IMPORT_DISK_SPACE_FACTOR", 3)))
    required = size * factor
    try:
        free = shutil.disk_usage(Path(settings.BASE_DIR)).free
    except OSError:
        return True, ""
    if free >= required:
        return True, ""
    return False, (
        "فضای خالی دیسک کافی نیست. برای «حذف همه و ایمپورت مجدد» حدود "
        f"{_format_size(required)} فضای آزاد لازم است، اما فقط "
        f"{_format_size(free)} آزاد است. چند فایل یا بکاپ قدیمی را "
        "پاک کنید و دوباره تلاش کنید."
    )
