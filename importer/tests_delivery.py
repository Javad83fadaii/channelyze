"""Delivery-stage tests: safe SQLite backups, retention and the backups page."""

import os
import shutil
import sqlite3
import tempfile
from collections import namedtuple
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse

from importer import backups as service


def _disk_usage(free: int):
    Usage = namedtuple("Usage", "total used free")
    return Usage(total=free, used=0, free=free)


class BackupFileTests(SimpleTestCase):
    """Retention, listing and disk checks do not need Django's test DB."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panel_backups_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.backups = self.tmp / "backups"
        self.backups.mkdir()
        self.override = override_settings(
            BACKUPS_DIR=self.backups, BACKUP_RETENTION=3
        )
        self.override.enable()
        self.addCleanup(self.override.disable)

    def _touch(self, name: str, content: bytes = b"x", mtime: float | None = None) -> Path:
        path = self.backups / name
        path.write_bytes(content)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def test_list_classifies_auto_manual_and_legacy(self):
        self._touch("db_auto_20260101_100000.sqlite3", mtime=100)
        self._touch("db_manual_20260101_110000.sqlite3", mtime=200)
        self._touch("db_20250101_090000.sqlite3", mtime=50)
        self._touch("notes.txt", mtime=300)

        items = service.list_backups()
        self.assertEqual(
            [item.name for item in items],
            [
                "db_manual_20260101_110000.sqlite3",
                "db_auto_20260101_100000.sqlite3",
                "db_20250101_090000.sqlite3",
            ],
        )
        kinds = {item.name: item.kind for item in items}
        self.assertEqual(kinds["db_manual_20260101_110000.sqlite3"], "manual")
        self.assertEqual(kinds["db_auto_20260101_100000.sqlite3"], "auto")
        self.assertEqual(kinds["db_20250101_090000.sqlite3"], "auto")

    def test_retention_keeps_only_newest_automatic_backups(self):
        for index in range(1, 6):
            self._touch(f"db_auto_2026010{index}_100000.sqlite3", mtime=index * 1000)
        deleted = service.apply_retention(3)
        self.assertEqual(len(deleted), 2)
        remaining = [item.name for item in service.list_backups()]
        self.assertEqual(
            remaining,
            [
                "db_auto_20260105_100000.sqlite3",
                "db_auto_20260104_100000.sqlite3",
                "db_auto_20260103_100000.sqlite3",
            ],
        )

    def test_manual_backups_are_never_deleted_by_retention(self):
        self._touch("db_manual_20250101_100000.sqlite3", mtime=10)
        self._touch("db_manual_20250102_100000.sqlite3", mtime=20)
        for index in range(1, 5):
            self._touch(f"db_auto_2026010{index}_100000.sqlite3", mtime=index * 100)

        service.apply_retention(1)
        remaining = [item.name for item in service.list_backups()]
        self.assertIn("db_manual_20250101_100000.sqlite3", remaining)
        self.assertIn("db_manual_20250102_100000.sqlite3", remaining)
        self.assertEqual(
            [name for name in remaining if name.startswith("db_auto_")],
            ["db_auto_20260104_100000.sqlite3"],
        )

    def test_folder_size_and_warning_cap(self):
        self._touch("db_auto_20260101_100000.sqlite3", b"a" * 10)
        self._touch("db_manual_20260102_100000.sqlite3", b"b" * 20)
        (self.backups / "extra.bin").write_bytes(b"c" * 5)

        self.assertEqual(service.backups_total_size(), 35)
        with override_settings(BACKUP_SIZE_WARNING_BYTES=30):
            over, total, cap = service.size_warning()
        self.assertTrue(over)
        self.assertEqual(total, 35)
        self.assertEqual(cap, 30)

    def test_delete_backup_validates_the_folder(self):
        valid = self._touch("db_manual_20260101_100000.sqlite3")
        outside = self.tmp / "db_manual_outside.sqlite3"
        outside.write_bytes(b"x")

        with self.assertRaises(ValueError):
            service.delete_backup(outside)
        self.assertTrue(outside.exists())

        service.delete_backup(valid)
        self.assertFalse(valid.exists())

    def test_disk_space_check_uses_three_times_the_csv(self):
        csv = self.tmp / "input.csv"
        csv.write_bytes(b"x" * 100)

        with mock.patch.object(service.shutil, "disk_usage", return_value=_disk_usage(200)):
            ok, message = service.check_disk_space(csv)
        self.assertFalse(ok)
        self.assertIn("فضای خالی دیسک کافی نیست", message)
        self.assertIn("300", message)  # 100 bytes * 3

        with mock.patch.object(
            service.shutil, "disk_usage", return_value=_disk_usage(10_000)
        ):
            ok, message = service.check_disk_space(csv)
        self.assertTrue(ok)
        self.assertEqual(message, "")


class BackupCreationTests(TransactionTestCase):
    """Creating a backup uses SQLite's safe online backup API."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panel_backup_create_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.backups = self.tmp / "backups"
        self.override = override_settings(BACKUPS_DIR=self.backups)
        self.override.enable()
        self.addCleanup(self.override.disable)

    def test_manual_backup_is_a_valid_sqlite_database(self):
        info = service.create_backup(manual=True)

        self.assertTrue(info.path.is_file())
        self.assertTrue(info.name.startswith("db_manual_"))
        with sqlite3.connect(str(info.path)) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        self.assertIn("channels_channel", tables)

    def test_automatic_backup_applies_retention(self):
        for _ in range(5):
            service.create_backup(manual=False)
        automatic = [item for item in service.list_backups() if item.kind == "auto"]
        self.assertEqual(len(automatic), 3)


class BackupsPageTests(TransactionTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panel_backup_page_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.backups = self.tmp / "backups"
        self.override = override_settings(BACKUPS_DIR=self.backups)
        self.override.enable()
        self.addCleanup(self.override.disable)

    def test_page_renders_with_empty_folder(self):
        response = self.client.get(reverse("importer:backups"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "بکاپ‌ها")
        self.assertContains(response, "هنوز هیچ بکاپی ساخته نشده است.")

    def test_create_button_makes_a_manual_backup(self):
        response = self.client.post(reverse("importer:backup_create"), follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "بکاپ دستی ساخته شد")
        self.assertTrue(any(self.backups.glob("db_manual_*.sqlite3")))

    def test_delete_button_removes_the_selected_backup(self):
        backup = self.backups / "db_manual_20260101_100000.sqlite3"
        self.backups.mkdir(parents=True, exist_ok=True)
        backup.write_bytes(b"x")

        response = self.client.post(
            reverse("importer:backup_delete", args=[backup.name]), follow=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "حذف شد")
        self.assertFalse(backup.exists())

    def test_delete_rejects_a_name_outside_the_folder(self):
        response = self.client.post(
            reverse("importer:backup_delete", args=["not-a-backup.txt"]),
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "حذف بکاپ ناموفق بود")
