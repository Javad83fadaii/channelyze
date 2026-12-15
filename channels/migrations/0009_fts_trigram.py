"""Rebuild the post FTS index with the trigram tokenizer.

The old unicode61 index only matched complete tokens, so a post search for
"فروش" missed "فروشگاه", while name/bio search already matched it. The
trigram tokenizer makes all three scopes behave like ``icontains``.

Existing databases are dropped, recreated and reindexed here. Fresh databases
already get trigram from the updated ``create_fts_schema`` helper.
"""

from django.db import migrations

from channels.fts import (
    FTS_TABLE,
    LEGACY_TOKENIZER,
    fts5_supported,
    fts_table_exists,
    rebuild_fts_schema,
    trigram_supported,
)


def _uses_trigram(connection) -> bool:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=%s",
            [FTS_TABLE],
        )
        row = cursor.fetchone()
    return bool(row and "trigram" in (row[0] or "").lower())


def switch_to_trigram(apps, schema_editor):
    connection = schema_editor.connection
    if not fts5_supported(connection):
        return
    alias = connection.alias
    if fts_table_exists(alias) and _uses_trigram(connection):
        return
    if not trigram_supported(connection):
        # SQLite < 3.34 has FTS5 but not the trigram tokenizer. Remove the
        # old unicode61 index so search_posts() uses its LIKE fallback.
        from channels.fts import drop_fts_schema

        drop_fts_schema(connection)
        return
    rebuild_fts_schema(connection)


def switch_to_unicode61(apps, schema_editor):
    connection = schema_editor.connection
    if not fts5_supported(connection):
        return
    rebuild_fts_schema(connection, tokenizer=LEGACY_TOKENIZER)


class Migration(migrations.Migration):
    dependencies = [
        ("channels", "0008_post_position_alter_post_kind_and_more"),
    ]

    operations = [
        migrations.RunPython(switch_to_trigram, switch_to_unicode61),
    ]
