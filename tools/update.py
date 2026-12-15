"""Safe in-place updater for the panel.

``update.bat`` calls this module with a dropped ``.zip`` file. The updater:

1. validates the zip and extracts it to a temporary folder;
2. removes protected entries from the extracted copy (database, user data,
   backups, logs, runtime, local secret key);
3. takes a manual SQLite backup of the live database;
4. snapshots the current code;
5. copies the new code over the old one (robocopy on Windows, a portable
   Python copy elsewhere);
6. runs ``manage.py migrate``;
7. on any failure restores the previous code and database (rollback).

The copy and rollback steps are pure Python by default so they can be tested
on macOS. ``--engine windows`` switches the extraction/copy steps to
PowerShell ``Expand-Archive`` and ``robocopy`` on a real Windows machine.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_NAME = "db.sqlite3"
HOST = "127.0.0.1"
FIRST_PORT = 8000
PORT_ATTEMPTS = 10
HEALTH_PATH = "/healthz/"

# Never overwritten by an update, even if the zip contains them.
PROTECTED_DIRS = {
    "data_input",
    "backups",
    "logs",
    "local",
    "runtime",
    "staticfiles",
    ".git",
    ".venv",
    "venv",
    "env",
}
PROTECTED_FILES = {
    DB_NAME,
    DB_NAME + "-wal",
    DB_NAME + "-shm",
    "config/local_settings.py",
    ".env",
    ".env.local",
}
SKIP_DIR_NAMES = {"__pycache__"}


class UpdateError(RuntimeError):
    """A user-facing update failure (Persian message)."""


# --- Protection -------------------------------------------------------------


def is_protected(relative: Path | str) -> bool:
    """True for paths that user data or local settings own."""
    relative = Path(relative)
    parts = relative.parts
    if not parts:
        return True
    if parts[0] in PROTECTED_DIRS:
        return True
    if parts[0] == DB_NAME or parts[0].startswith(DB_NAME):
        return True
    if relative.as_posix() in PROTECTED_FILES:
        return True
    name = parts[-1]
    if name == DB_NAME or name.startswith(DB_NAME):
        return True
    return False


def _iter_code_files(root: Path):
    """Yield ``(path, relative)`` for updatable code files under ``root``."""
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if is_protected(relative):
            continue
        if any(part in SKIP_DIR_NAMES for part in relative.parts):
            continue
        if relative.suffix in {".pyc", ".pyo"}:
            continue
        yield path, relative


def prune_protected(root: Path) -> list[str]:
    """Delete protected entries inside an extracted payload; return them."""
    removed: list[str] = []
    for path in sorted(root.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        relative = path.relative_to(root)
        if not is_protected(relative):
            continue
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                path.unlink()
            except OSError:
                continue
        removed.append(relative.as_posix())
    return removed


# --- Zip handling -----------------------------------------------------------


def validate_zip_members(zip_path: Path) -> None:
    """Reject unsafe paths (absolute, ``..`` or symlinks)."""
    try:
        archive = zipfile.ZipFile(zip_path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise UpdateError("فایل zip خراب است یا باز نمی‌شود.") from exc
    with archive:
        for info in archive.infolist():
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or (len(name) >= 2 and name[1] == ":"):
                raise UpdateError("zip شامل مسیر مطلق غیرمجاز است.")
            parts = Path(name).parts
            if ".." in parts:
                raise UpdateError("zip شامل مسیر خارج از پوشه پروژه است.")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise UpdateError("zip شامل پیوند (symlink) است و مجاز نیست.")


def _extract_with_zipfile(zip_path: Path, destination: Path) -> None:
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(destination)


def _extract_with_powershell(zip_path: Path, destination: Path) -> None:
    def quote(value: Path) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    command = (
        f"Expand-Archive -LiteralPath {quote(zip_path)} "
        f"-DestinationPath {quote(destination)} -Force"
    )
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise UpdateError(
            "باز کردن فایل zip با PowerShell ناموفق بود: "
            + (result.stderr or "").strip()
        )


def extract_zip(zip_path: Path, destination: Path, engine: str = "auto") -> None:
    validate_zip_members(zip_path)
    destination.mkdir(parents=True, exist_ok=True)
    use_windows = engine == "windows" or (engine == "auto" and os.name == "nt")
    if use_windows:
        _extract_with_powershell(zip_path, destination)
    else:
        _extract_with_zipfile(zip_path, destination)


def _payload_root(staging: Path) -> Path:
    """Support zips that contain one wrapper folder around the project."""
    if (staging / "manage.py").is_file():
        return staging
    children = [item for item in staging.iterdir() if item.is_dir()]
    if len(children) == 1 and (children[0] / "manage.py").is_file():
        return children[0]
    raise UpdateError("فایل zip ساختار پروژه را ندارد؛ manage.py پیدا نشد.")


# --- Backup / restore -------------------------------------------------------


def _unique(directory: Path, prefix: str, suffix: str = ".sqlite3") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = directory / f"{prefix}{stamp}{suffix}"
    counter = 1
    while target.exists():
        target = directory / f"{prefix}{stamp}_{counter}{suffix}"
        counter += 1
    return target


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


def backup_database(db_path: Path, backups_dir: Path) -> Path | None:
    """Take a manual SQLite backup before the update; ``None`` without a DB."""
    if not db_path.is_file():
        return None
    target = _unique(backups_dir, "db_manual_before_update_")
    try:
        _copy_sqlite(db_path, target)
    except sqlite3.Error as exc:
        try:
            target.unlink()
        except OSError:
            pass
        raise UpdateError(
            "تهیه بکاپ از دیتابیس قبل از به‌روزرسانی ممکن نشد."
        ) from exc
    return target


def restore_database(backup_path: Path, db_path: Path) -> None:
    temp = db_path.with_name(db_path.name + ".rollback_tmp")
    try:
        _copy_sqlite(backup_path, temp)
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


# --- Code copy / rollback ---------------------------------------------------


def _copy_overlay(source: Path, destination: Path) -> int:
    copied = 0
    for path, relative in _iter_code_files(source):
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied += 1
    return copied


def _robocopy(source: Path, destination: Path) -> int:
    result = subprocess.run(
        [
            "robocopy",
            str(source),
            str(destination),
            "/E",
            "/NFL",
            "/NDL",
            "/NJH",
            "/NJS",
            "/NP",
        ],
        capture_output=True,
        text=True,
    )
    # robocopy uses 0..7 for success (8+ is a real error).
    if result.returncode > 7:
        raise UpdateError(
            "کپی فایل‌ها با robocopy ناموفق بود: "
            + (result.stdout or result.stderr or "").strip()
        )
    return len(list(_iter_code_files(source)))


def apply_update(payload: Path, project_dir: Path, engine: str = "auto") -> int:
    use_windows = engine == "windows" or (engine == "auto" and os.name == "nt")
    if use_windows:
        return _robocopy(payload, project_dir)
    return _copy_overlay(payload, project_dir)


def snapshot_code(project_dir: Path) -> Path:
    snapshot = Path(tempfile.mkdtemp(prefix="panel_code_snapshot_"))
    _copy_overlay(project_dir, snapshot)
    return snapshot


def restore_snapshot(
    snapshot: Path, project_dir: Path, remove_extra: set[Path] | None = None
) -> None:
    keep = {relative for _, relative in _iter_code_files(snapshot)}
    for path, relative in list(_iter_code_files(project_dir)):
        if relative in keep:
            continue
        if remove_extra is not None and relative not in remove_extra:
            continue
        try:
            path.unlink()
        except OSError:
            pass
    _copy_overlay(snapshot, project_dir)


# --- Migration --------------------------------------------------------------


def run_migrations(
    project_dir: Path, python_exe: str | None = None, log=print
) -> None:
    executable = python_exe or sys.executable
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    log(
        "در حال اجرای مهاجرت دیتابیس (migrate)؛ اگر دیتابیس بزرگ است "
        "این مرحله ممکن است چند دقیقه طول بکشد..."
    )
    process = subprocess.Popen(
        [executable, "manage.py", "migrate", "--noinput"],
        cwd=str(project_dir),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    started = time.monotonic()
    stop = threading.Event()

    def progress_heartbeat() -> None:
        while not stop.wait(15):
            elapsed = int(time.monotonic() - started)
            log(f"  ... مهاجرت دیتابیس همچنان در حال اجراست ({elapsed} ثانیه)")

    heartbeat = threading.Thread(target=progress_heartbeat, daemon=True)
    heartbeat.start()
    output_lines: list[str] = []
    try:
        assert process.stdout is not None
        for line in process.stdout:
            text = line.rstrip()
            if text:
                output_lines.append(text)
        returncode = process.wait()
    finally:
        stop.set()
        heartbeat.join(timeout=1)
    if returncode != 0:
        raise UpdateError(
            "اجرای migrate ناموفق بود: " + "\n".join(output_lines).strip()[-800:]
        )
    log("مهاجرت دیتابیس با موفقیت انجام شد.")


# --- Full update ------------------------------------------------------------


def update(
    zip_path: Path | str,
    project_dir: Path | str = BASE_DIR,
    *,
    python_exe: str | None = None,
    migrate_runner=None,
    engine: str = "auto",
    log=print,
) -> dict:
    """Run the whole update and return a result dictionary."""
    zip_path = Path(zip_path)
    project_dir = Path(project_dir)
    if not zip_path.is_file():
        raise UpdateError("فایل zip پیدا نشد.")
    if zip_path.suffix.lower() != ".zip":
        raise UpdateError("فایل انتخاب‌شده zip نیست.")

    staging = Path(tempfile.mkdtemp(prefix="panel_update_"))
    snapshots: list[Path] = []
    try:
        extract_zip(zip_path, staging, engine=engine)
        payload = _payload_root(staging)
        removed = prune_protected(payload)
        if removed:
            log("فایل‌های محافظت‌شده از بسته حذف شدند: " + ", ".join(removed))

        db_path = project_dir / DB_NAME
        backup = backup_database(db_path, project_dir / "backups")
        if backup is not None:
            log(f"بکاپ دیتابیس ساخته شد: {backup.name}")

        snapshot = snapshot_code(project_dir)
        snapshots.append(snapshot)
        payload_files = {relative for _, relative in _iter_code_files(payload)}

        if migrate_runner is None:
            runner = lambda directory, executable: run_migrations(  # noqa: E731
                directory, executable, log=log
            )
        else:
            runner = migrate_runner
        try:
            copied = apply_update(payload, project_dir, engine=engine)
            log(f"{copied} فایل کد جایگزین شد؛ اجرای migrate...")
            runner(project_dir, python_exe)
        except Exception as exc:  # noqa: BLE001 - rollback on any failure
            log("به‌روزرسانی ناموفق بود؛ بازگردانی نسخه قبلی...")
            restore_snapshot(snapshot, project_dir, remove_extra=payload_files)
            if backup is not None:
                restore_database(backup, db_path)
            return {
                "ok": False,
                "rolled_back": True,
                "backup": str(backup) if backup else None,
                "error": str(exc),
            }

        return {
            "ok": True,
            "rolled_back": False,
            "backup": str(backup) if backup else None,
            "copied": copied,
            "error": "",
        }
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        for snapshot in snapshots:
            shutil.rmtree(snapshot, ignore_errors=True)


# --- CLI --------------------------------------------------------------------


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="به‌روزرسانی امن پنل از یک فایل zip"
    )
    parser.add_argument("zip_file", nargs="?", help="فایل zip نسخه جدید")
    parser.add_argument(
        "--engine",
        choices=["auto", "python", "windows"],
        default="auto",
        help="روش کپی (auto به‌طور خودکار انتخاب می‌کند)",
    )
    args = parser.parse_args(argv)

    if not args.zip_file:
        print("فایل zip نسخه جدید را روی update.bat بکشید یا به آن بدهید.")
        return 1

    if panel_running():
        print("پنل در حال اجراست. ابتدا پنجره پنل را ببندید و بعد دوباره")
        print("به‌روزرسانی را اجرا کنید تا دیتابیس و فایل‌ها سالم بمانند.")
        return 2

    try:
        result = update(Path(args.zip_file), engine=args.engine)
    except UpdateError as exc:
        print(f"[خطا] {exc}")
        return 1

    if result["rolled_back"]:
        print("[خطا] به‌روزرسانی انجام نشد و نسخه قبلی بازگردانی شد.")
        print(f"علت: {result['error']}")
        if result.get("backup"):
            print(f"بکاپ ایمنی: {Path(result['backup']).name}")
        return 1

    print("به‌روزرسانی با موفقیت انجام شد.")
    if result.get("backup"):
        print(f"بکاپ قبل از به‌روزرسانی: {Path(result['backup']).name}")
    print("حالا start.bat را اجرا کنید.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
