"""Tests for the importer UI flow and the import_channels command (stage 4)."""

import csv
import shutil
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from categories.models import CategorizationJob
from channels.models import Channel, Post

from .models import ImportJob
from .services import SAMPLE_LIMIT

SAMPLE_PATH = Path(settings.DATA_INPUT_DIR) / "sample_200.csv"
EXPECTED_ROWS = 200
EXPECTED_POSTS = 1136


def sample_available() -> bool:
    return SAMPLE_PATH.is_file()


class ImportFoldersMixin:
    """Fresh folders for backups/logs and an inline (synchronous) job runner."""

    def setUp(self):
        super().setUp()
        if not sample_available():
            self.skipTest("data_input/sample_200.csv موجود نیست")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.data_input = self.root / "data_input"
        self.backups = self.root / "backups"
        self.logs = self.root / "logs"
        for folder in (self.data_input, self.backups, self.logs):
            folder.mkdir()

        self._settings = override_settings(
            DATA_INPUT_DIR=self.data_input,
            BACKUPS_DIR=self.backups,
            LOGS_DIR=self.logs,
            IMPORTER_SYNC_JOBS=True,
        )
        self._settings.enable()
        self.addCleanup(self._settings.disable)

    def copy_sample(self, name: str = "sample_200.csv") -> Path:
        target = self.data_input / name
        shutil.copy2(SAMPLE_PATH, target)
        return target


class ImportTestBase(ImportFoldersMixin, TestCase):
    """Upsert-only flows can run inside a test transaction."""


class ReplaceImportTestBase(ImportFoldersMixin, TransactionTestCase):
    """Replace mode deletes data and copies the database, so no outer transaction."""


class ImporterUiTests(ImportTestBase):
    def test_index_lists_csv_files_in_data_input(self):
        self.copy_sample()

        response = self.client.get(reverse("importer:index"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "sample_200.csv")
        self.assertContains(response, "data_input")
        self.assertContains(response, "آپلود")
        self.assertNotContains(response, "ایمپورت CSV")
        self.assertContains(response, "ایمپورت داده")

    def test_index_hides_readme_and_apple_double_files(self):
        self.copy_sample()
        (self.data_input / "README.txt").write_text("راهنما", encoding="utf-8")
        (self.data_input / "._README.txt").write_text("junk", encoding="utf-8")

        response = self.client.get(reverse("importer:index"))

        self.assertNotContains(response, "README.txt")
        self.assertContains(response, "sample_200.csv")

    @override_settings(
        CATEGORIZATION_SYNC_JOBS=True,
        ADMIN_EXTRACTION_SYNC_JOBS=True,
    )
    def test_done_channel_import_shows_pipeline_button_and_starts_jobs(self):
        job = ImportJob.objects.create(
            file_path=str(self.data_input / "sample_200.csv"),
            file_name="sample_200.csv",
            mode=ImportJob.Mode.UPSERT,
            status=ImportJob.Status.DONE,
            is_preview=False,
        )
        response = self.client.get(reverse("importer:job", args=[job.pk]))
        self.assertContains(response, "اجرای دسته‌بندی و استخراج ادمین‌ها")

        response = self.client.post(
            reverse("importer:run_pipeline", args=[job.pk])
        )
        categorize_job = CategorizationJob.objects.order_by("-pk").first()
        self.assertIsNotNone(categorize_job)
        self.assertEqual(categorize_job.status, CategorizationJob.Status.DONE)
        self.assertRedirects(
            response, reverse("categories:job", args=[categorize_job.pk])
        )

    def test_preview_creates_a_done_preview_job_and_writes_nothing(self):
        self.copy_sample()

        response = self.client.post(
            reverse("importer:preview"),
            {"file_name": "sample_200.csv", "mode": "upsert"},
        )

        job = ImportJob.objects.get()
        self.assertRedirects(response, reverse("importer:job", args=[job.pk]))
        self.assertTrue(job.is_preview)
        self.assertEqual(job.status, ImportJob.Status.DONE)
        self.assertEqual(job.progress, 100)
        self.assertEqual(job.total_rows, EXPECTED_ROWS)
        self.assertEqual(job.created, EXPECTED_ROWS)
        self.assertEqual(Channel.objects.count(), 0)
        self.assertEqual(Post.objects.count(), 0)

        summary = job.summary
        self.assertEqual(len(summary["samples"]), SAMPLE_LIMIT)
        self.assertEqual(summary["rejected_samples"], [])

    def test_job_page_shows_preview_summary_and_confirm_form(self):
        self.copy_sample()
        self.client.post(
            reverse("importer:preview"),
            {"file_name": "sample_200.csv", "mode": "upsert"},
        )
        job = ImportJob.objects.get()

        response = self.client.get(reverse("importer:job", args=[job.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "نتیجه پیش‌نمایش")
        self.assertContains(response, "تأیید و اجرا")
        self.assertContains(response, "۱۰ ردیف نمونه")

    def test_start_imports_the_file(self):
        self.copy_sample()
        self.client.post(
            reverse("importer:preview"),
            {"file_name": "sample_200.csv", "mode": "upsert"},
        )

        response = self.client.post(
            reverse("importer:start"),
            {"file_name": "sample_200.csv", "mode": "upsert"},
        )

        job = ImportJob.objects.order_by("-pk").first()
        self.assertRedirects(response, reverse("importer:job", args=[job.pk]))
        self.assertFalse(job.is_preview)
        self.assertEqual(job.status, ImportJob.Status.DONE)
        self.assertEqual(Channel.objects.count(), EXPECTED_ROWS)
        self.assertEqual(Post.objects.count(), EXPECTED_POSTS)
        self.assertEqual(job.posts_created, EXPECTED_POSTS)

    def test_second_job_is_refused_while_one_is_running(self):
        self.copy_sample()
        ImportJob.objects.create(
            file_path=str(self.data_input / "sample_200.csv"),
            file_name="sample_200.csv",
            mode=ImportJob.Mode.UPSERT,
            status=ImportJob.Status.RUNNING,
        )

        response = self.client.post(
            reverse("importer:preview"),
            {"file_name": "sample_200.csv", "mode": "upsert"},
        )

        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "در حال اجراست", status_code=409)
        self.assertEqual(ImportJob.objects.count(), 1)

    def test_unknown_file_is_rejected(self):
        response = self.client.post(
            reverse("importer:preview"),
            {"file_name": "missing.csv", "mode": "upsert"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "پیدا نشد", status_code=400)
        self.assertEqual(ImportJob.objects.count(), 0)

    def test_job_status_json_reports_counters(self):
        self.copy_sample()
        self.client.post(
            reverse("importer:preview"),
            {"file_name": "sample_200.csv", "mode": "upsert"},
        )
        job = ImportJob.objects.get()

        response = self.client.get(reverse("importer:job_status", args=[job.pk]))
        payload = response.json()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload["status"], "done")
        self.assertEqual(payload["progress"], 100)
        self.assertEqual(payload["counters"]["total_rows"], EXPECTED_ROWS)
        self.assertEqual(payload["counters"]["created"], EXPECTED_ROWS)
        self.assertIsNotNone(payload["finished_at"])

    def test_errors_file_can_be_downloaded(self):
        # A broken row produces a log file that the job page offers.
        source = self.copy_sample("broken.csv")
        rows = list(csv.DictReader(source.open(encoding="utf-8-sig", newline="")))
        header = list(rows[0].keys())
        with source.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=header)
            writer.writeheader()
            bad = dict(rows[0])
            bad["تعداد اعضا"] = "نامعتبر"
            writer.writerows([bad, rows[1]])

        self.client.post(
            reverse("importer:start"),
            {"file_name": "broken.csv", "mode": "upsert"},
        )
        job = ImportJob.objects.get()

        self.assertEqual(job.rejected, 1)
        response = self.client.get(reverse("importer:job_errors", args=[job.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        body = b"".join(response.streaming_content).decode("utf-8-sig")
        self.assertIn("عدد نامعتبر", body)

    def test_missing_errors_file_returns_404(self):
        job = ImportJob.objects.create(
            file_path=str(self.data_input / "x.csv"),
            file_name="x.csv",
            mode=ImportJob.Mode.UPSERT,
            status=ImportJob.Status.DONE,
        )
        response = self.client.get(reverse("importer:job_errors", args=[job.pk]))
        self.assertEqual(response.status_code, 404)


class ImportCommandTests(ImportTestBase):
    def run_command(self, *args, **options):
        from io import StringIO

        out = StringIO()
        call_command("import_channels", *args, stdout=out, stderr=StringIO(), **options)
        return out.getvalue()

    def test_dry_run_writes_nothing(self):
        self.copy_sample()

        output = self.run_command("sample_200.csv", dry_run=True)

        self.assertIn("پیش‌نمایش", output)
        self.assertEqual(Channel.objects.count(), 0)
        self.assertEqual(Post.objects.count(), 0)

    def test_real_import_creates_channels(self):
        self.copy_sample()

        output = self.run_command("sample_200.csv")

        self.assertIn("ایمپورت", output)
        self.assertEqual(Channel.objects.count(), EXPECTED_ROWS)
        self.assertEqual(Post.objects.count(), EXPECTED_POSTS)

    def test_missing_file_raises_command_error(self):
        with self.assertRaises(CommandError):
            self.run_command("nope.csv")


class ReplaceModeUiTests(ReplaceImportTestBase):
    def test_replace_requires_explicit_confirmation(self):
        self.copy_sample()
        self.client.post(
            reverse("importer:preview"),
            {"file_name": "sample_200.csv", "mode": "replace"},
        )
        job = ImportJob.objects.get()
        self.assertContains(
            self.client.get(reverse("importer:job", args=[job.pk])),
            "حذف همه را تأیید می‌کنم",
        )

        response = self.client.post(
            reverse("importer:start"),
            {"file_name": "sample_200.csv", "mode": "replace"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "تأیید دوباره", status_code=400)
        self.assertFalse(ImportJob.objects.filter(is_preview=False).exists())
        self.assertEqual(Channel.objects.count(), 0)

        response = self.client.post(
            reverse("importer:start"),
            {"file_name": "sample_200.csv", "mode": "replace", "confirm": "yes"},
        )
        started = ImportJob.objects.order_by("-pk").first()
        self.assertRedirects(response, reverse("importer:job", args=[started.pk]))
        self.assertEqual(Channel.objects.count(), EXPECTED_ROWS)
        self.assertEqual(Post.objects.count(), EXPECTED_POSTS)

    def test_replace_mode_from_command(self):
        from io import StringIO

        self.copy_sample()
        call_command("import_channels", "sample_200.csv", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(Channel.objects.count(), EXPECTED_ROWS)

        out = StringIO()
        call_command(
            "import_channels", "sample_200.csv", mode="replace", stdout=out, stderr=StringIO()
        )

        self.assertIn("replace", out.getvalue())
        self.assertIn("پشتیبان دیتابیس", out.getvalue())
        self.assertEqual(Channel.objects.count(), EXPECTED_ROWS)
        self.assertTrue(any(self.backups.glob("db_*.sqlite3")))
