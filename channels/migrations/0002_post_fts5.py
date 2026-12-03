"""Create the FTS5 index for Post.text_norm.

When the local SQLite build has no FTS5 module, the migration skips the table
and ``channels.fts.search_posts()`` falls back to a LIKE query.
"""

from django.db import migrations

from channels.fts import create_fts_schema, drop_fts_schema


def create_fts(apps, schema_editor):
    create_fts_schema(schema_editor.connection)


def drop_fts(apps, schema_editor):
    drop_fts_schema(schema_editor.connection)


class Migration(migrations.Migration):
    dependencies = [
        ("channels", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(create_fts, drop_fts),
    ]
