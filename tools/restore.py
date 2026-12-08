"""Restore a database backup from the ``backups`` folder.

``restore.bat`` calls this module. It refuses to run while the panel is up,
lists the backups with a number, takes a safety backup of the current database
and replaces it only after an explicit confirmation.

The same functions are importable and testable on macOS:

    python3 -m tools.restore --list
    python3 -m tools.restore --restore db_manual_20260101_120000.sqlite3 --yes
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_NAME = "db.sqlite3"
BACKUP_SUFFIX = ".sqlite3"
AUTO_PREFIX = "db_auto_"
MANUAL_PREFIX = "db_manual_"
LEGACY_PREFIX = "db_"
HOST = "127.0.0.1"
FIRST_PORT = 8000
PORT_ATTEMPTS = 10
HEALTH_PATH = "/healthz/"


def backups_dir() -> Path:
    return Path(os.environ.get("PANEL_BACKUPS_DIR", BASE_DIR / "backups"))


def database_path() -> Path:
    return Path(os.environ.get("PANEL_DB_PATH", BASE_DIR / DB_NAME))


def classify(name: str) -> str | None:
    if not name.endswith(BACKUP_SUFFIX):
        return None
    if name.startswith(MANUAL_PREFIX):
        return "manual"
    if name.startswith(AUTO_PREFIX):
        return "auto"
    if name.startswith(LEGACY_PREFIX):
        return "auto"
    return None


def list_backups(directory: Path | None = None) -> list[dict]:
    directory = directory or backups_dir()
    items: list[dict] = []
    if not directory.is_dir():
        return items
    for path in directory.iterdir():
        kind = classify(path.name)
        if kind is None or not path.is_file():
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        items.append(
            {
                "path": path,
                "name": path.name,
                "kind": kind,
                "size_mb": round(stat.st_size / 1_048_576, 2),
                "modified": datetime.fromtimestamp(stat.st_mtime),
            }
        )
    items.sort(key=lambda item: item["modified"], reverse=True)
    return items


def kind_label(kind: str) -> str:
    return "دستی" if kind == "manual" else "خودکار"


def _panel_url_on(port: int) -> str | None:
    url = f"http://{HOST}:{port}"
    try:
        with urllib.request.urlopen(  # noqa: S310 - fixed localhost URL
            url + HEALTH_PATH, timeout=0.6
        ) as response:
            data = json.loads(response.read(64 * 1024).decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return url if data.get("app") == "channel-panel" else None


def panel_running() -> bool:
    return any(
        _panel_url_on(port) is not None
        for port in range(FIRST_PORT, FIRST_PORT + PORT_ATTEMPTS)
    )


def _copy_sqlite(source: Path, destination: Path) -> None:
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


def _unique(directory: Path, prefix: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = directory / f"{prefix}{stamp}{BACKUP_SUFFIX}"
    counter = 1
    while target.exists():
        target = directory / f"{prefix}{stamp}_{counter}{BACKUP_SUFFIX}"
        counter += 1
    return target


def safety_backup(db_path: Path | None = None, directory: Path | None = None) -> Path | None:
    """Back up the current database before restoring over it."""
    db_path = db_path or database_path()
    directory = directory or backups_dir()
    if not db_path.is_file():
        return None
    target = _unique(directory, "db_manual_before_restore_")
    _copy_sqlite(db_path, target)
    return target


def restore(source: Path, db_path: Path | None = None) -> None:
    """Replace the live database with ``source`` (safety backup is caller's job)."""
    source = Path(source)
    if classify(source.name) is None or not source.is_file():
        raise ValueError("فایل بکاپ انتخاب‌شده معتبر نیست.")
    db_path = Path(db_path or database_path())
    db_path.parent.mkdir(parents=True, exist_ok=True)
    temp = db_path.with_name(db_path.name + ".restore_tmp")
    try:
        _copy_sqlite(source, temp)
        for suffix in ("-wal", "-shm"):
            stale = Path(str(db_path) + suffix)
            try:
                stale.unlink()
            except FileNotFoundError:
                pass
        os.replace(temp, db_path)
    finally:
        try:
            temp.unlink()
        except OSError:
            pass


def _print_backups(items: list[dict]) -> None:
    for index, item in enumerate(items, start=1):
        print(
            f"  [{index}] {item['name']}  |  "
            f"{item['modified'].strftime('%Y-%m-%d %H:%M')}  |  "
            f"{item['size_mb']} مگابایت  |  {kind_label(item['kind'])}"
        )


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    parser = argparse.ArgumentParser(description="بازگردانی بکاپ دیتابیس پنل")
    parser.add_argument("--list", action="store_true", help="فقط فهرست بکاپ‌ها")
    parser.add_argument("--restore", metavar="NAME", help="نام فایل بکاپ برای بازگردانی")
    parser.add_argument("--yes", action="store_true", help="تأیید بدون پرسش")
    parser.add_argument("--skip-running-check", action="store_true")
    parser.add_argument("--backups-dir", type=Path)
    parser.add_argument("--db", type=Path)
    args = parser.parse_args(argv)

    directory = args.backups_dir or backups_dir()
    db_path = args.db or database_path()

    if not args.skip_running_check and panel_running():
        print("پنل در حال اجراست. ابتدا پنجره پنل را ببندید (یا Ctrl+C بزنید)")
        print("و بعد دوباره restore.bat را اجرا کنید.")
        return 2

    items = list_backups(directory)
    if not items:
        print("هیچ بکاپی در پوشه backups پیدا نشد.")
        print("اول از صفحه «بکاپ‌ها» یک بکاپ بگیرید.")
        return 1

    if args.list:
        print("بکاپ‌های موجود:")
        _print_backups(items)
        return 0

    if args.restore:
        match = next((item for item in items if item["name"] == args.restore), None)
        if match is None:
            print("بکاپی با این نام پیدا نشد.")
            return 1
    else:
        print("بکاپ‌های موجود:")
        _print_backups(items)
        try:
            raw = input("شماره بکاپ موردنظر (خالی = انصراف): ").strip()
        except EOFError:
            raw = ""
        if not raw:
            print("بازگردانی لغو شد.")
            return 0
        if not raw.isdigit() or not (1 <= int(raw) <= len(items)):
            print("شماره وارد‌شده معتبر نیست.")
            return 1
        match = items[int(raw) - 1]

    print()
    print(f"بکاپ انتخاب‌شده: {match['name']}")
    print(f"تاریخ: {match['modified'].strftime('%Y-%m-%d %H:%M')}")
    if not args.yes:
        try:
            answer = input("دیتابیس فعلی با این بکاپ جایگزین شود؟ (yes/N): ").strip()
        except EOFError:
            answer = ""
        if answer.lower() not in {"y", "yes", "بله"}:
            print("بازگردانی لغو شد.")
            return 0

    safety = safety_backup(db_path, directory)
    if safety is not None:
        print(f"بکاپ ایمنی از دیتابیس فعلی ساخته شد: {safety.name}")
    restore(Path(match["path"]), db_path)
    print("بازگردانی با موفقیت انجام شد.")
    print("حالا start.bat را اجرا کنید.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
