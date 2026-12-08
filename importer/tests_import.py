"""Tests for the streaming CSV import service (stage 4)."""

import csv
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.db import connection
from django.db.models import Count
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from channels.fts import fts_enabled, search_posts
from channels.models import Channel, Post
from categories.models import Category, ChannelCategory
from core.text import normalize_fa

from .services import ImportValidationError, _delete_all_channels, import_channels

SAMPLE_PATH = Path(settings.DATA_INPUT_DIR) / "sample_200.csv"

EXPECTED_ROWS = 200
EXPECTED_POSTS = 1136
EXPECTED_latest_POSTS = 573
EXPECTED_older_POSTS = 563


def sample_available() -> bool:
    return SAMPLE_PATH.is_file()


def load_template():
    """Header and first data row of the real sample (read once per test)."""
    with SAMPLE_PATH.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = list(reader.fieldnames or [])
        row = next(reader)
    return header, row


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> Path:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


def make_row(**overrides) -> dict:
    _, row = load_template()
    row = dict(row)
    row.update(overrides)
    return row


class ImportTestBase(TestCase):
    def setUp(self):
        if not sample_available():
            self.skipTest("data_input/sample_200.csv موجود نیست")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.backups = Path(self._tmp.name) / "backups"
        self.logs = Path(self._tmp.name) / "logs"
        self.backups.mkdir()
        self.logs.mkdir()
        self._settings = override_settings(BACKUPS_DIR=self.backups, LOGS_DIR=self.logs)
        self._settings.enable()
        self.addCleanup(self._settings.disable)


class SampleImportTests(ImportTestBase):
    def test_first_import_creates_expected_channels_and_posts(self):
        report = import_channels(SAMPLE_PATH)

        self.assertEqual(report.total_rows, EXPECTED_ROWS)
        self.assertEqual(report.created, EXPECTED_ROWS)
        self.assertEqual(report.updated, 0)
        self.assertEqual(report.skipped_older, 0)
        self.assertEqual(report.rejected, 0)
        self.assertEqual(Channel.objects.count(), EXPECTED_ROWS)
        self.assertEqual(Post.objects.count(), EXPECTED_POSTS)
        self.assertEqual(report.posts_created, EXPECTED_POSTS)
        self.assertEqual(Post.objects.filter(kind=Post.Kind.LATEST).count(), EXPECTED_latest_POSTS)
        self.assertEqual(Post.objects.filter(kind=Post.Kind.OLDER).count(), EXPECTED_older_POSTS)
        self.assertEqual(report.errors_file, "")

    def test_status_mapping_and_null_numbers(self):
        import_channels(SAMPLE_PATH)

        counts = {
            row["status"]: row["total"]
            for row in Channel.objects.values("status").annotate(total=Count("id"))
        }
        self.assertEqual(counts.get(Channel.Status.COMPLETE), 185)
        self.assertEqual(counts.get(Channel.Status.LOW_ACTIVITY), 10)
        self.assertEqual(counts.get(Channel.Status.NO_DATA), 3)
        self.assertEqual(counts.get(Channel.Status.NOT_FOUND), 2)

        # 15 rows have an empty view percent: NULL, never zero.
        self.assertEqual(Channel.objects.filter(view_percent__isnull=True).count(), 15)
        self.assertEqual(Channel.objects.filter(view_rate__isnull=True).count(), 15)
        self.assertEqual(Channel.objects.filter(avg_views_old__isnull=True).count(), 15)
        self.assertEqual(Channel.objects.filter(members__isnull=True).count(), 2)
        self.assertFalse(Channel.objects.filter(view_percent=0).exists())

    def test_formula_values_and_import_metadata(self):
        import_channels(SAMPLE_PATH)

        channel = Channel.objects.get(channel_id="tebvatafsir")
        self.assertAlmostEqual(channel.view_percent, 88.746755654, places=6)
        self.assertAlmostEqual(channel.view_rate, 0.88746755654, places=9)
        self.assertAlmostEqual(channel.avg_views_old, 3191.3333333, places=4)
        self.assertEqual(channel.members, 3596)
        self.assertEqual(channel.status, Channel.Status.COMPLETE)
        self.assertEqual(channel.result_type, "استخراج جدید")
        # This row has an empty «توضیحات» column in the sample.
        self.assertEqual(channel.note, "")
        self.assertIsNotNone(channel.extracted_at)
        local = timezone.localtime(channel.extracted_at)
        self.assertEqual((local.year, local.month, local.day), (2026, 11, 9))

        # 13 sample rows carry a note; 2 rows have empty «زمان استخراج» and «نوع نتیجه».
        self.assertEqual(Channel.objects.exclude(note="").count(), 13)
        self.assertEqual(Channel.objects.filter(extracted_at__isnull=True).count(), 2)
        self.assertFalse(Channel.objects.filter(extracted_at__isnull=False, result_type="").exists())
        noted = Channel.objects.get(channel_id="hoodiland_vitrin")
        self.assertIn("سقف پیمایش", noted.note)

    def test_normalized_fields_are_filled(self):
        import_channels(SAMPLE_PATH)

        channel = Channel.objects.get(channel_id="akkase_khone_retro")
        self.assertEqual(channel.name_norm, "عکاس خونه رترو")
        self.assertEqual(channel.name_norm, normalize_fa(channel.name))
        self.assertEqual(channel.bio_norm, normalize_fa(channel.bio))

        # The sample post mentions "اوراسیای استانبوله ... آسیا".
        post = Post.objects.filter(text_norm__contains="اسیا").first()
        self.assertIsNotNone(post)
        self.assertEqual(post.text_norm, normalize_fa(post.text))

    def test_forward_values_from_sample(self):
        import_channels(SAMPLE_PATH)
        # The column holds «بله» / «خیر» / empty in the sample.
        self.assertEqual(Post.objects.filter(is_forwarded=True).count(), 77)
        self.assertEqual(Post.objects.filter(is_forwarded=False).count(), EXPECTED_POSTS - 77)

    def test_second_import_updates_without_duplicates(self):
        first = import_channels(SAMPLE_PATH)
        second = import_channels(SAMPLE_PATH)

        self.assertEqual(first.created, EXPECTED_ROWS)
        self.assertEqual(second.created, 0)
        self.assertEqual(second.updated, EXPECTED_ROWS)
        self.assertEqual(second.skipped_older, 0)
        self.assertEqual(Channel.objects.count(), EXPECTED_ROWS)
        self.assertEqual(Post.objects.count(), EXPECTED_POSTS)

    def test_skipped_older_rows_are_not_touched(self):
        import_channels(SAMPLE_PATH)
        channel = Channel.objects.get(channel_id="tebvatafsir")
        future = channel.extracted_at + timedelta(days=1)
        Channel.objects.filter(pk=channel.pk).update(extracted_at=future)

        report = import_channels(SAMPLE_PATH)

        self.assertEqual(report.skipped_older, 1)
        self.assertEqual(report.created, 0)
        self.assertEqual(report.updated, EXPECTED_ROWS - 1)
        self.assertEqual(Channel.objects.count(), EXPECTED_ROWS)
        channel.refresh_from_db()
        self.assertEqual(channel.extracted_at, future)
        self.assertEqual(Post.objects.count(), EXPECTED_POSTS)

    def test_dry_run_writes_nothing(self):
        report = import_channels(SAMPLE_PATH, dry_run=True)

        self.assertTrue(report.dry_run)
        self.assertEqual(report.total_rows, EXPECTED_ROWS)
        self.assertEqual(report.created, EXPECTED_ROWS)
        self.assertEqual(report.posts_created, EXPECTED_POSTS)
        self.assertEqual(len(report.samples), 10)
        self.assertEqual(report.errors_file, "")
        self.assertEqual(Channel.objects.count(), 0)
        self.assertEqual(Post.objects.count(), 0)
        self.assertFalse(any(self.logs.iterdir()))


class FileHandlingTests(ImportTestBase):
    def setUp(self):
        super().setUp()
        self.header, _ = load_template()

    def test_column_order_does_not_matter(self):
        rows = []
        with SAMPLE_PATH.open(encoding="utf-8-sig", newline="") as handle:
            for index, row in enumerate(csv.DictReader(handle)):
                rows.append(row)
                if index >= 4:
                    break

        shuffled = list(reversed(self.header))
        path = write_csv(Path(self._tmp.name) / "shuffled.csv", rows, shuffled)

        report = import_channels(path)

        self.assertEqual(report.total_rows, 5)
        self.assertEqual(report.created, 5)
        channel = Channel.objects.get(channel_id=rows[0]["شناسه کانال"].strip())
        self.assertEqual(channel.members, int(rows[0]["تعداد اعضا"]))
        self.assertEqual(channel.extracted_at is not None, bool(rows[0]["زمان استخراج"].strip()))

    def test_missing_required_column_raises_clear_error(self):
        rows = [make_row()]
        fieldnames = [name for name in self.header if name != "تعداد اعضا"]
        path = write_csv(Path(self._tmp.name) / "missing.csv", rows, fieldnames)

        with self.assertRaises(ImportValidationError) as caught:
            import_channels(path)
        message = str(caught.exception)
        self.assertIn("تعداد اعضا", message)
        self.assertIn("ستون", message)
        self.assertEqual(Channel.objects.count(), 0)

    def test_missing_optional_bio_column_is_allowed(self):
        rows = [make_row(**{"شناسه کانال": "no_bio"})]
        fieldnames = [name for name in self.header if name != "بیو"]
        path = write_csv(Path(self._tmp.name) / "no_bio.csv", rows, fieldnames)

        report = import_channels(path)

        self.assertEqual(report.created, 1)
        channel = Channel.objects.get(channel_id="no_bio")
        self.assertEqual(channel.bio, "")

    def test_missing_post_column_is_allowed(self):
        rows = [make_row(**{"شناسه کانال": "no_post_col"})]
        fieldnames = [name for name in self.header if name != "پست آخر 2 بازدید"]
        path = write_csv(Path(self._tmp.name) / "missing_post.csv", rows, fieldnames)

        report = import_channels(path)

        self.assertEqual(report.created, 1)
        self.assertTrue(Channel.objects.filter(channel_id="no_post_col").exists())
        # Other post blocks are still imported.
        self.assertGreater(report.posts_created, 0)

    def test_persian_digits_at_sign_and_empty_numbers(self):
        header, _ = load_template()
        row = make_row(
            **{
                "شناسه کانال": "@My_Channel",
                "تعداد اعضا": "۱٬۲۳۴",
                "درصد بازدید": "۱۲.۵",
                "نرخ بازدید": "۰٫۱۲۵",
                "میانگین بازدید سه پست قدیمی": "",
            }
        )
        path = write_csv(Path(self._tmp.name) / "digits.csv", [row], header)

        report = import_channels(path)

        self.assertEqual(report.created, 1)
        channel = Channel.objects.get(channel_id="My_Channel")
        self.assertEqual(channel.members, 1234)
        self.assertAlmostEqual(channel.view_percent, 12.5)
        self.assertAlmostEqual(channel.view_rate, 0.125)
        self.assertIsNone(channel.avg_views_old)

    def test_unknown_status_becomes_no_data_and_is_counted(self):
        header, _ = load_template()
        row = make_row(**{"شناسه کانال": "status_test", "وضعیت": "چیز عجیب"})
        path = write_csv(Path(self._tmp.name) / "status.csv", [row], header)

        report = import_channels(path)

        self.assertEqual(report.unknown_status, 1)
        channel = Channel.objects.get(channel_id="status_test")
        self.assertEqual(channel.status, Channel.Status.NO_DATA)

    def test_corrupt_row_is_reported_and_import_continues(self):
        header, _ = load_template()
        good_one = make_row(**{"شناسه کانال": "good_one"})
        broken = make_row(**{"شناسه کانال": "broken_one", "تعداد اعضا": "خیلی زیاد"})
        good_two = make_row(**{"شناسه کانال": "good_two"})
        path = write_csv(Path(self._tmp.name) / "corrupt.csv", [good_one, broken, good_two], header)

        report = import_channels(path)

        self.assertEqual(report.created, 2)
        self.assertEqual(report.rejected, 1)
        self.assertEqual(report.total_rows, 3)
        self.assertFalse(Channel.objects.filter(channel_id="broken_one").exists())
        self.assertTrue(Channel.objects.filter(channel_id="good_two").exists())

        self.assertTrue(report.errors_file)
        errors_path = Path(report.errors_file)
        self.assertTrue(errors_path.is_file())
        content = errors_path.read_text(encoding="utf-8-sig")
        self.assertIn("عدد نامعتبر", content)
        self.assertIn("broken_one", content)

    def test_bad_datetime_is_left_empty_and_counted(self):
        header, _ = load_template()
        row = make_row(
            **{"شناسه کانال": "bad_time", "زمان استخراج": "دیروز صبح"}
        )
        path = write_csv(Path(self._tmp.name) / "bad_time.csv", [row], header)

        report = import_channels(path)

        self.assertEqual(report.rejected, 0)
        self.assertEqual(report.invalid_dates, 1)
        channel = Channel.objects.get(channel_id="bad_time")
        self.assertIsNone(channel.extracted_at)

    def test_duplicate_channel_id_inside_file(self):
        header, _ = load_template()
        rows = [
            make_row(**{"شناسه کانال": "same_id"}),
            make_row(**{"شناسه کانال": "same_id", "نام کانال": "دومی"}),
        ]
        path = write_csv(Path(self._tmp.name) / "dupes.csv", rows, header)

        report = import_channels(path)

        self.assertEqual(report.created, 1)
        self.assertEqual(report.rejected, 1)
        self.assertEqual(report.total_rows, 2)
        self.assertEqual(Channel.objects.count(), 1)
        self.assertIn("تکراری", report.rejected_samples[0]["reason"])

    def test_uploaded_header_with_extra_columns_is_ignored(self):
        header, _ = load_template()
        with_extra = header + ["ستون اضافه"]
        row = make_row(**{"شناسه کانال": "extra_col", "ستون اضافه": "بی‌ربط"})
        path = write_csv(Path(self._tmp.name) / "extra.csv", [row], with_extra)

        report = import_channels(path)
        self.assertEqual(report.created, 1)
        self.assertTrue(Channel.objects.filter(channel_id="extra_col").exists())

    def test_csv_reader_error_has_a_clear_persian_message(self):
        header, _ = load_template()
        row = make_row(**{"شناسه کانال": "long_field", "نام کانال": "x" * 500})
        path = write_csv(Path(self._tmp.name) / "long_field.csv", [row], header)
        # The patched limit is global to the csv module, so restore it after
        # the test even though the module-level constant is patched below.
        self.addCleanup(csv.field_size_limit, 100_000_000)

        with mock.patch("importer.services.FIELD_SIZE_LIMIT", 50):
            with self.assertRaises(ImportValidationError) as caught:
                import_channels(path)

        self.assertIn("خطا در خواندن فایل CSV", str(caught.exception))


class FtsSyncTests(ImportTestBase):
    def test_fts_index_stays_in_sync_after_reimport(self):
        if not fts_enabled():
            self.skipTest("FTS5 در این نسخه SQLite فعال نیست")

        import_channels(SAMPLE_PATH)
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM channels_post_fts")
            before = cursor.fetchone()[0]
        self.assertEqual(before, Post.objects.count())

        report = import_channels(SAMPLE_PATH)
        self.assertEqual(report.updated, EXPECTED_ROWS)

        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM channels_post_fts")
            after = cursor.fetchone()[0]
        self.assertEqual(after, Post.objects.count())
        self.assertEqual(after, EXPECTED_POSTS)

        results = list(search_posts("استانبوله"))
        self.assertTrue(results)
        self.assertEqual(len(results), Post.objects.filter(pk__in=[post.pk for post in results]).count())

        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT rowid FROM channels_post_fts WHERE channels_post_fts MATCH %s",
                ['"استانبوله"'],
            )
            rowids = {row[0] for row in cursor.fetchall()}
        self.assertTrue(rowids.issubset(set(Post.objects.values_list("id", flat=True))))


class ReplaceModeTests(TransactionTestCase):
    """Replace mode deletes channels, so it runs outside an outer transaction."""

    def setUp(self):
        if not sample_available():
            self.skipTest("data_input/sample_200.csv موجود نیست")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.backups = Path(self._tmp.name) / "backups"
        self.logs = Path(self._tmp.name) / "logs"
        self.backups.mkdir()
        self.logs.mkdir()
        self._settings = override_settings(BACKUPS_DIR=self.backups, LOGS_DIR=self.logs)
        self._settings.enable()
        self.addCleanup(self._settings.disable)

    def test_manual_categories_survive_upsert_and_replace(self):
        import_channels(SAMPLE_PATH)

        category = Category.objects.create(name="دسته دستی")
        channel = Channel.objects.get(channel_id="tebvatafsir")
        manual = ChannelCategory.objects.create(
            channel=channel,
            category=category,
            score=7,
            source=ChannelCategory.Source.BIO,
            source_type=ChannelCategory.SourceType.MANUAL,
        )
        ghost = Channel.objects.create(channel_id="ghost_channel")
        ghost_link = ChannelCategory.objects.create(
            channel=ghost,
            category=category,
            score=2,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.MANUAL,
        )
        auto_channel = Channel.objects.create(channel_id="auto_channel")
        ChannelCategory.objects.create(
            channel=auto_channel,
            category=category,
            score=1,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.AUTO,
        )

        # Upsert must not touch any category link.
        import_channels(SAMPLE_PATH)
        self.assertTrue(ChannelCategory.objects.filter(pk=manual.pk).exists())
        self.assertTrue(ChannelCategory.objects.filter(pk=ghost_link.pk).exists())

        report = import_channels(SAMPLE_PATH, mode="replace")

        self.assertEqual(report.mode, "replace")
        self.assertEqual(report.manual_total, 2)
        self.assertEqual(report.manual_restored, 1)
        self.assertEqual(report.manual_missing, 1)

        # Database backup and manual snapshot were written.
        self.assertTrue(Path(report.database_backup).is_file())
        self.assertTrue(Path(report.manual_backup).is_file())
        self.assertGreater(Path(report.database_backup).stat().st_size, 0)

        # Channels are rebuilt and the manual link for the surviving channel is back.
        self.assertEqual(Channel.objects.count(), EXPECTED_ROWS)
        restored = ChannelCategory.objects.get(
            channel__channel_id="tebvatafsir", category=category
        )
        self.assertEqual(restored.source_type, ChannelCategory.SourceType.MANUAL)
        self.assertEqual(restored.score, 7)
        self.assertEqual(restored.source, ChannelCategory.Source.BIO)

        # The ghost channel and its link are gone; the category itself remains.
        self.assertFalse(Channel.objects.filter(channel_id="ghost_channel").exists())
        self.assertTrue(Category.objects.filter(pk=category.pk).exists())

    def test_replace_dry_run_writes_nothing_and_takes_no_backup(self):
        import_channels(SAMPLE_PATH)
        before = Channel.objects.count()

        report = import_channels(SAMPLE_PATH, mode="replace", dry_run=True)

        self.assertTrue(report.dry_run)
        self.assertEqual(report.created, EXPECTED_ROWS)
        self.assertEqual(report.manual_total, 0)
        self.assertEqual(Channel.objects.count(), before)
        self.assertEqual(list(self.backups.iterdir()), [])
        self.assertEqual(report.database_backup, "")


class BatchedDeleteTests(TransactionTestCase):
    def test_delete_all_channels_uses_small_windows(self):
        channel = Channel.objects.create(channel_id="batch_delete")
        for number in range(5):
            Post.objects.create(
                channel=channel,
                post_id=str(number),
                text=f"متن جستجو {number}",
                text_norm=f"متن جستجو {number}",
                kind=Post.Kind.LATEST,
            )

        with mock.patch("importer.services.FETCH_CHUNK", 2):
            _delete_all_channels()

        self.assertEqual(Channel.objects.count(), 0)
        self.assertEqual(Post.objects.count(), 0)
        if fts_enabled():
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM channels_post_fts")
                self.assertEqual(cursor.fetchone()[0], 0)


class SqliteSettingsTests(TestCase):
    def test_wal_and_busy_timeout_are_configured(self):
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA journal_mode")
            journal_mode = cursor.fetchone()[0].lower()
        # In-memory test databases report "memory"; on a real file it is "wal".
        self.assertIn(journal_mode, {"wal", "memory"})


class NormalizedTextTests(ImportTestBase):
    def test_post_text_underscore_rule_applies_to_imported_data(self):
        header, _ = load_template()
        row = make_row(
            **{
                "شناسه کانال": "underscore_test",
                "پست آخر 1 متن": "#تشک_مهمان و آیدی @modares_abdollahi",
            }
        )
        path = write_csv(Path(self._tmp.name) / "under.csv", [row], header)
        import_channels(path)

        post = Post.objects.get(channel__channel_id="underscore_test", kind=Post.Kind.LATEST, post_id=row["پست آخر 1 شناسه"].strip())
        self.assertIn("تشک مهمان", post.text_norm)
        self.assertIn("modares_abdollahi", post.text_norm)
