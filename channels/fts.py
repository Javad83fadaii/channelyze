"""Full-text search for post texts, with a LIKE fallback.

Some SQLite builds do not ship the FTS5 module. Everything must keep working
in that case, so callers use ``search_posts()`` instead of raw FTS queries.
"""

from functools import lru_cache

from django.db import DatabaseError, connections

FTS_TABLE = "channels_post_fts"
POST_TABLE = "channels_post"


@lru_cache(maxsize=2)
def fts5_available(alias="default") -> bool:
    """Return True when this SQLite connection supports FTS5."""
    try:
        return fts5_supported(connections[alias])
    except Exception:
        return False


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
    """Both the SQLite module and the FTS table have to be available."""
    return fts5_available(alias) and fts_table_exists(alias)


def create_fts_schema(connection) -> bool:
    """Create the FTS table and sync triggers. Returns False if unsupported."""
    if not fts5_supported(connection):
        return False

    with connection.cursor() as cursor:
        cursor.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE} USING fts5("
            "text_norm, "
            f"content='{POST_TABLE}', "
            "content_rowid='id', "
            "tokenize='unicode61 remove_diacritics 2'"
            ")"
        )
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
    return True


def drop_fts_schema(connection) -> None:
    """Remove the FTS table and its triggers (safe to call repeatedly)."""
    with connection.cursor() as cursor:
        for suffix in ("ai", "ad", "au"):
            cursor.execute(f"DROP TRIGGER IF EXISTS {FTS_TABLE}_{suffix}")
        cursor.execute(f"DROP TABLE IF EXISTS {FTS_TABLE}")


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
