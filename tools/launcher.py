"""Launcher for the local panel.

Called by start.bat. If an instance is already running it simply opens the
browser again. Otherwise it runs migrations, finds a free port, opens the
browser and starts the local server with the bundled Python.
"""

import json
import os
import socket
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
HOST = "127.0.0.1"
FIRST_PORT = 8000
PORT_ATTEMPTS = 10
LOG_FILE = BASE_DIR / "logs" / "launcher.log"
HEALTH_PATH = "/healthz/"


def _prepare_console() -> None:
    """Show Persian text correctly in the Windows console."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _print_banner() -> None:
    print("=" * 46)
    print("  پنل تحلیل کانال‌ها")
    print("=" * 46)


def _panel_url_on(port: int) -> str | None:
    """Return the panel URL if our panel answers the health check on ``port``."""
    url = f"http://{HOST}:{port}"
    try:
        with urllib.request.urlopen(  # noqa: S310 - fixed localhost URL
            url + HEALTH_PATH, timeout=0.6
        ) as response:
            if response.status != 200:
                return None
            data = json.loads(response.read(64 * 1024).decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None
    if data.get("app") == "channel-panel":
        return url
    return None


def _find_running_instance() -> str | None:
    """URL of an already-running panel, if there is one."""
    for port in range(FIRST_PORT, FIRST_PORT + PORT_ATTEMPTS):
        url = _panel_url_on(port)
        if url is not None:
            return url
    return None


def _port_is_free(port: int) -> bool:
    """A port is free when nothing accepts a connection on it.

    A plain bind() would also fail for recently closed connections that are
    still in TIME_WAIT; the server itself can bind such ports again.
    """
    if _panel_url_on(port) is not None:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((HOST, port)) != 0


def _pick_port() -> int | None:
    for port in range(FIRST_PORT, FIRST_PORT + PORT_ATTEMPTS):
        if _port_is_free(port):
            return port
    return None


def _open_url(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001 - the URL is printed as a fallback
        pass


def _open_browser_when_ready(url: str, port: int, timeout: float = 30) -> None:
    """Wait until the server accepts connections, then open the browser."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            if sock.connect_ex((HOST, port)) == 0:
                _open_url(url)
                return
        time.sleep(0.4)


def _check_writable() -> bool:
    """The panel writes the DB, logs and backups next to the project."""
    probe = BASE_DIR / f".write_probe_{os.getpid()}"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _write_error_log() -> None:
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as handle:
            handle.write("\n--- launcher error ---\n")
            handle.write(traceback.format_exc())
    except OSError:
        pass


def main() -> int:
    os.chdir(BASE_DIR)
    sys.path.insert(0, str(BASE_DIR))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

    _print_banner()

    running = _find_running_instance()
    if running is not None:
        print("پنل از قبل در حال اجراست.")
        print(f"آدرس پنل: {running}")
        print("همان پنجره باز شده را استفاده کنید.")
        print("برای بستن پنل، پنجره قبلیِ خط فرمان را ببندید یا Ctrl+C بزنید.")
        if not os.environ.get("PANEL_NO_BROWSER"):
            _open_url(running)
        return 0

    if not _check_writable():
        print("[خطا] پوشه برنامه قابل نوشتن نیست.")
        print("پنل باید بتواند دیتابیس، بکاپ و فایل گزارش را کنار خودش بسازد.")
        print("پوشه را از حالت فقط‌خواندنی خارج کنید یا کل پوشه را در مسیر دیگری")
        print("مثل دسکتاپ کپی کنید و دوباره start.bat را اجرا کنید.")
        return 1

    print("در حال آماده‌سازی پایگاه داده...")

    try:
        (BASE_DIR / "logs").mkdir(parents=True, exist_ok=True)
    except OSError:
        pass

    import django
    from django.core.management import call_command

    django.setup()
    call_command("migrate", interactive=False, verbosity=0)

    port = _pick_port()
    if port is None:
        print(f"[خطا] پورت‌های {FIRST_PORT} تا {FIRST_PORT + PORT_ATTEMPTS - 1} اشغال هستند.")
        print("لطفاً برنامه‌ای که از این پورت‌ها استفاده می‌کند را ببندید و دوباره تلاش کنید.")
        return 1

    url = f"http://{HOST}:{port}/"
    if not os.environ.get("PANEL_NO_BROWSER"):
        threading.Thread(
            target=_open_browser_when_ready,
            args=(url, port),
            daemon=True,
        ).start()

    print()
    print(f"پنل آماده است: {url}")
    print("اگر مرورگر به‌طور خودکار باز نشد، آدرس بالا را در مرورگر وارد کنید.")
    print("برای بستن پنل: این پنجره را ببندید یا Ctrl+C را بزنید.")
    print()

    call_command("runserver", f"{HOST}:{port}", "--noreload")
    return 0


if __name__ == "__main__":
    _prepare_console()
    try:
        exit_code = main()
    except KeyboardInterrupt:
        print("\nپنل متوقف شد.")
        exit_code = 0
    except Exception:  # noqa: BLE001 - show a friendly Persian message
        _write_error_log()
        print("\n[خطا] اجرای پنل ممکن نشد.")
        print("جزئیات کامل خطا در فایل logs/launcher.log ذخیره شد.")
        print("پوشه runtime را بررسی کنید یا این فایل را برای پشتیبانی بفرستید.")
        exit_code = 1
    sys.exit(exit_code)
