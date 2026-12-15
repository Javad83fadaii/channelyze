"""Django settings for the local channel analysis panel.

The panel runs only on localhost, with a bundled Python and SQLite.
No network access is required.
"""

import secrets
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# ``manage.py test`` must not keep cross-test caches (data availability).
TESTING = len(sys.argv) > 1 and sys.argv[1] == "test"


def _load_or_create_secret_key() -> str:
    """Keep ``SECRET_KEY`` in a local file outside the code tree.

    The file is generated once on first run. If the folder is read-only the
    panel still starts with an in-memory key (sessions simply reset).
    """
    key_path = BASE_DIR / "local" / "secret_key.txt"
    try:
        key = key_path.read_text(encoding="utf-8").strip()
        if len(key) >= 32:
            return key
    except OSError:
        pass

    key = secrets.token_urlsafe(50)
    try:
        key_path.parent.mkdir(parents=True, exist_ok=True)
        key_path.write_text(key + "\n", encoding="utf-8")
    except OSError:
        pass
    return key


# Local-only project: the key lives in local/secret_key.txt, never in source.
SECRET_KEY = _load_or_create_secret_key()

# Delivery runs like production: no debug pages, only the local host.
DEBUG = False

ALLOWED_HOSTS = ["127.0.0.1", "localhost"]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
    "channels",
    "categories",
    "importer",
    "admins",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "builtins": ["core.templatetags.core_extras"],
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "config.context_processors.panel_info",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        # WAL lets the UI keep reading while a background import writes.
        # The timeout makes concurrent writers wait instead of failing with
        # "database is locked".
        "OPTIONS": {
            "timeout": 30,
            "init_command": "PRAGMA journal_mode=WAL;",
            "transaction_mode": "IMMEDIATE",
        },
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Persian UI, Iranian time zone.
LANGUAGE_CODE = "fa"
TIME_ZONE = "Asia/Tehran"
USE_I18N = True
USE_TZ = True

# Static files are served locally; the Persian font lives in static/fonts.
STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Project folders used by later stages (CSV/Excel input and database backups).
DATA_INPUT_DIR = BASE_DIR / "data_input"
BACKUPS_DIR = BASE_DIR / "backups"
LOGS_DIR = BASE_DIR / "logs"

for _folder in (DATA_INPUT_DIR, BACKUPS_DIR, LOGS_DIR):
    try:
        _folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        # A read-only folder is reported by the launcher with a Persian message.
        pass

# Backups: only the newest N automatic snapshots are kept. Manual backups are
# never deleted automatically. The page warns above BACKUP_SIZE_WARNING_BYTES.
BACKUP_RETENTION = 3
BACKUP_SIZE_WARNING_BYTES = 5 * 1024**3
# A replace-import needs roughly this many times the CSV size free on disk.
IMPORT_DISK_SPACE_FACTOR = 3
# Safety cap for the number of posts imported for a single channel row.
IMPORT_MAX_POSTS_PER_CHANNEL = 50

# Stage 4: background import jobs.
# When true, jobs run inline (used by tests instead of a background thread).
IMPORTER_SYNC_JOBS = False
# Stage 5: background categorization jobs.
CATEGORIZATION_SYNC_JOBS = False
# Admin extraction runs inline in tests instead of a background thread.
ADMIN_EXTRACTION_SYNC_JOBS = False
# Handles present in more channels than this are shown as a shared/high-volume
# account. They are never removed automatically.
ADMIN_SHARED_ACCOUNT_THRESHOLD = 50

# Above this many rows the channel UI switches to an explicit exporting state,
# and Excel exports run as a background job with a progress endpoint.
EXPORT_ASYNC_THRESHOLD = 20000
# Uploads are only meant for small files; big CSV files belong in data_input/.
IMPORTER_MAX_UPLOAD_MB = 25

PANEL_NAME = "پنل تحلیل کانال‌ها"
PANEL_VERSION = "۱.۰.۰"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {
            "format": "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
        },
        "file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": LOGS_DIR / "panel.log",
            "maxBytes": 1024 * 1024,
            "backupCount": 3,
            "encoding": "utf-8",
            "formatter": "standard",
        },
    },
    "loggers": {
        "django.server": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "django.request": {
            "handlers": ["file", "console"],
            "level": "ERROR",
            "propagate": False,
        },
    },
    "root": {
        "handlers": ["file", "console"],
        "level": "WARNING",
    },
}
