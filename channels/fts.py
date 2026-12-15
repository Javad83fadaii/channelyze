"""Full-text search for post texts, with a LIKE fallback.

Some SQLite builds do not ship the FTS5 module. Everything must keep working
in that case, so callers use ``search_posts()`` instead of raw FTS queries.
"""

from contextlib import contextmanager
from functools import lru_cache

from django.db import DatabaseError, connections

FTS_TABLE = "channels_post_fts"
POST_TABLE = "channels_post"
# Trigram makes post search behave like name/bio ``icontains``: "فروش" finds
# "فروشگاه" instead of requiring a complete unicode61 token.
DEFAULT_TOKENIZER = "trigram"
LEGACY_TOKENIZER = "unicode61 remove_diacritics 2"
# The trigram tokenizer was added to FTS5 in SQLite 3.34.0. Older builds
# reject ``tokenize='trigram'`` and must keep using LIKE.
TRIGRAM_MIN_VERSION = (3, 34, 0)


@lru_cache(maxsize=2)
def fts5_available(alias="default") -> bool:
    """Return True when this SQLite connection supports FTS5."""
    try:
        return fts5_supported(connections[alias])
    except Exception:
        return False


def sqlite_version_info(connection) -> tuple[int, ...]:
    """Return the SQLite library version as a comparable tuple."""
    getter = getattr(connection, "get_database_version", None)
    if callable(getter):
        version = getter()
        if version:
            return tuple(int(part) for part in version)
    with connection.cursor() as cursor:
        cursor.execute("SELECT sqlite_version()")
        raw = cursor.fetchone()[0]
    return tuple(int(part) for part in str(raw).split("."))


def fts5_supported(connection) -> bool:
    """Probe FTS5 on an existing connection (used by migrations too)."""
    if connection.vendor != "sqlite":
        return False
    try:
        with connection.cursor() as cursor:
            cursor.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.__fts5_probe USING fts5(x)")
            cursor.execute("DROP TABLE IF EXISTS temp.__fts5_probe")
    except DatabaseError:
        return False
    return True


def trigram_supported(connection) -> bool:
    """Probe FTS5's trigram tokenizer on an existing connection.

    The version check gives older SQLite builds a clean fallback, and the
    probe catches builds whose FTS5 was compiled without the trigram
    tokenizer even when their version number looks new enough.
    """
    if connection.vendor != "sqlite":
        return False
    try:
        if sqlite_version_info(connection) < TRIGRAM_MIN_VERSION:
            return False
    except Exception:
        return False
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS temp.__trigram_probe "
                "USING fts5(x, tokenize='trigram')"
            )
            cursor.execute("DROP TABLE IF EXISTS temp.__trigram_probe")
    except DatabaseError:
        try:
            with connection.cursor() as cursor:
                cursor.execute("DROP TABLE IF EXISTS temp.__trigram_probe")
        except DatabaseError:
            pass
        return False
    return True


def trigram_available(alias="default") -> bool:
    """Return True when this SQLite connection supports FTS5 trigram."""
    try:
        return trigram_supported(connections[alias])
    except Exception:
        return False


def fts_fallback_warning(alias="default") -> str:
    """Persian warning when post search has to fall back from trigram to LIKE."""
    if connections[alias].vendor != "sqlite":
        return ""
    if fts_enabled(alias):
        return ""
    if not fts5_available(alias):
        return ""
    try:
        version = sqlite_version_info(connections[alias])
        version_text = ".".join(str(part) for part in version)
    except Exception:
        version_text = "نامشخص"
    return (
        f"نسخه SQLite ({version_text}) از tokenizer=trigram پشتیبانی نمی‌کند "
        "(نیازمند SQLite 3.34 یا جدیدتر)؛ جستجوی پست‌ها به‌جای ایندکس FTS "
        "با جستجوی ساده LIKE و کندتر انجام می‌شود."
    )


def fts_table_exists(alias="default") -> bool:
    """True when the FTS table created by the migration is present."""
    try:
        with connections[alias].cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = %s",
                [FTS_TABLE],
            )
            return cursor.fetchone() is not None
    except DatabaseError:
        return False


def fts_enabled(alias="default") -> bool:
    """FTS5, the trigram tokenizer and the FTS table all have to be available."""
    return (
        fts5_available(alias)
        and trigram_available(alias)
        and fts_table_exists(alias)
    )


def _create_fts_triggers(connection) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            f"CREATE TRIGGER IF NOT EXISTS {FTS_TABLE}_ai AFTER INSERT ON {POST_TABLE} "
            f"BEGIN INSERT INTO {FTS_TABLE}(rowid, text_norm) "
            "VALUES (new.id, new.text_norm); END"
        )
        cursor.execute(
            f"CREATE TRIGGER IF NOT EXISTS {FTS_TABLE}_ad AFTER DELETE ON {POST_TABLE} "
            f"BEGIN INSERT INTO {FTS_TABLE}({FTS_TABLE}, rowid, text_norm) "
            "VALUES ('delete', old.id, old.text_norm); END"
        )
        cursor.execute(
            f"CREATE TRIGGER IF NOT EXISTS {FTS_TABLE}_au AFTER UPDATE ON {POST_TABLE} "
            f"BEGIN INSERT INTO {FTS_TABLE}({FTS_TABLE}, rowid, text_norm) "
            "VALUES ('delete', old.id, old.text_norm); "
            f"INSERT INTO {FTS_TABLE}(rowid, text_norm) "
            "VALUES (new.id, new.text_norm); END"
        )


def _drop_fts_triggers(connection) -> None:
    with connection.cursor() as cursor:
        for suffix in ("ai", "ad", "au"):
            cursor.execute(f"DROP TRIGGER IF EXISTS {FTS_TABLE}_{suffix}")


def create_fts_schema(connection, tokenizer: str | None = None) -> bool:
    """Create the FTS table and sync triggers. Returns False if unsupported."""
    if not fts5_supported(connection):
        return False
    tokenizer = tokenizer or DEFAULT_TOKENIZER
    if tokenizer == DEFAULT_TOKENIZER and not trigram_supported(connection):
        return False

    with connection.cursor() as cursor:
        cursor.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE} USING fts5("
            "text_norm, "
            f"content='{POST_TABLE}', "
            "content_rowid='id', "
            f"tokenize='{tokenizer}'"
            ")"
        )
    _create_fts_triggers(connection)
    return True


def drop_fts_schema(connection) -> None:
    """Remove the FTS table and its triggers (safe to call repeatedly)."""
    _drop_fts_triggers(connection)
    with connection.cursor() as cursor:
        cursor.execute(f"DROP TABLE IF EXISTS {FTS_TABLE}")


def rebuild_fts_schema(connection, tokenizer: str | None = None) -> bool:
    """Drop, recreate and reindex the FTS table.

    Used by the trigram migration for databases created with the old
    unicode61 tokenizer. Returns False when this SQLite build lacks FTS5.
    """
    if not fts5_supported(connection):
        return False
    drop_fts_schema(connection)
    if not create_fts_schema(connection, tokenizer=tokenizer):
        return False
    with connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {FTS_TABLE}({FTS_TABLE}) VALUES('rebuild')"
        )
    return True


@contextmanager
def deferred_fts_sync(alias="default"):
    """Pause FTS triggers during bulk import and rebuild the index once.

    Trigram tokenization is expensive per row; letting SQLite insert every
    post through the triggers makes a full CSV import several times slower.
    The index is rebuilt in one pass on exit, and the triggers are restored
    even when the import fails so later edits stay in sync.
    """
    connection = connections[alias]
    if not fts_enabled(alias):
        yield False
        return
    _drop_fts_triggers(connection)
    try:
        yield True
    finally:
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"INSERT INTO {FTS_TABLE}({FTS_TABLE}) VALUES('rebuild')"
                )
        finally:
            _create_fts_triggers(connection)


def _match_expression(term: str) -> str:
    """Turn user input into a safe FTS5 phrase query."""
    return '"' + term.replace('"', '""') + '"'


def search_posts(term: str, queryset=None, alias="default"):
    """Search ``Post.text_norm`` and return a QuerySet.

    Uses FTS5 when possible and falls back to ``LIKE`` otherwise. Any FTS
    failure (missing table, bad query) also falls back, so it never raises.
    """
    from .models import Post

    posts = queryset if queryset is not None else Post.objects.all()
    term = (term or "").strip()
    if not term:
        return posts

    # The trigram tokenizer cannot match fewer than three characters.
    if any(len(token) < 3 for token in term.split()):
        return posts.filter(text_norm__icontains=term)

    if fts_enabled(alias):
        try:
            with connections[alias].cursor() as cursor:
                cursor.execute(
                    f"SELECT rowid FROM {FTS_TABLE} WHERE {FTS_TABLE} MATCH %s",
                    [_match_expression(term)],
                )
                post_ids = [row[0] for row in cursor.fetchall()]
            return posts.filter(pk__in=post_ids)
        except DatabaseError:
            pass

    return posts.filter(text_norm__icontains=term)
