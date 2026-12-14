"""Tests for the delivery tooling: safe updater and restore helper."""

import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from django.test import SimpleTestCase

from tools import restore as restore_tool
from tools import update as updater


def _noop_migrate(project_dir, python_exe):
    return None


def _create_database(path: Path, values: list[str]) -> None:
    connection = sqlite3.connect(str(path))
    try:
        connection.execute("CREATE TABLE marker (value TEXT NOT NULL)")
        connection.executemany(
            "INSERT INTO marker (value) VALUES (?)", [(value,) for value in values]
        )
        connection.commit()
    finally:
        connection.close()


def _values(path: Path) -> list[str]:
    connection = sqlite3.connect(str(path))
    try:
        return [row[0] for row in connection.execute("SELECT value FROM marker")]
    finally:
        connection.close()


class UpdaterTests(SimpleTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panel_update_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.project = self.tmp / "project"
        self.project.mkdir()
        (self.project / "manage.py").write_text("print('old')\n", encoding="utf-8")
        (self.project / "config").mkdir()
        (self.project / "config" / "settings.py").write_text("OLD\n", encoding="utf-8")
        (self.project / "data_input").mkdir()
        (self.project / "data_input" / "keep.csv").write_text("keep", encoding="utf-8")
        _create_database(self.project / "db.sqlite3", ["original"])

    def _zip(self, files: dict[str, bytes | str]) -> Path:
        path = self.tmp / "update.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        return path

    def _safety_backups(self) -> list[Path]:
        return list((self.project / "backups").glob("db_manual_before_update_*.sqlite3"))

    def test_protected_folders_and_database_are_never_overwritten(self):
        archive = self._zip(
            {
                "manage.py": "print('new')\n",
                "config/settings.py": "NEW\n",
                "new_feature.py": "print('feature')\n",
                "db.sqlite3": b"not a database",
                "data_input/evil.csv": b"evil",
                "backups/evil.sqlite3": b"evil",
                "logs/evil.log": b"evil",
                "local/secret_key.txt": b"evil",
            }
        )

        result = updater.update(
            archive, self.project, migrate_runner=_noop_migrate, log=lambda *_: None
        )

        self.assertTrue(result["ok"])
        self.assertFalse(result["rolled_back"])
        # New code was copied.
        self.assertEqual(
            (self.project / "config" / "settings.py").read_text(encoding="utf-8"),
            "NEW\n",
        )
        self.assertTrue((self.project / "new_feature.py").is_file())
        # Protected data stayed untouched.
        self.assertEqual(
            (self.project / "data_input" / "keep.csv").read_text(encoding="utf-8"),
            "keep",
        )
        self.assertFalse((self.project / "data_input" / "evil.csv").exists())
        self.assertFalse((self.project / "backups" / "evil.sqlite3").exists())
        self.assertFalse((self.project / "logs" / "evil.log").exists())
        self.assertFalse((self.project / "local" / "secret_key.txt").exists())
        self.assertEqual(_values(self.project / "db.sqlite3"), ["original"])

    def test_database_is_backed_up_before_code_is_replaced(self):
        archive = self._zip(
            {
                "manage.py": "print('new')\n",
                "config/settings.py": "NEW\n",
            }
        )
        result = updater.update(
            archive, self.project, migrate_runner=_noop_migrate, log=lambda *_: None
        )

        self.assertTrue(result["ok"])
        backups = self._safety_backups()
        self.assertEqual(len(backups), 1)
        self.assertEqual(_values(backups[0]), ["original"])

    def test_failed_migration_rolls_back_code_and_database(self):
        archive = self._zip(
            {
                "manage.py": "print('new manage')\n",
                "config/settings.py": "NEW\n",
                "new_only.py": "print('only in new version')\n",
            }
        )

        def failing_migrate(project_dir, python_exe):
            db = Path(project_dir) / "db.sqlite3"
            connection = sqlite3.connect(str(db))
            try:
                connection.execute("INSERT INTO marker (value) VALUES ('changed')")
                connection.commit()
            finally:
                connection.close()
            raise RuntimeError("migrate boom")

        result = updater.update(
            archive,
            self.project,
            migrate_runner=failing_migrate,
            log=lambda *_: None,
        )

        self.assertFalse(result["ok"])
        self.assertTrue(result["rolled_back"])
        self.assertIn("migrate boom", result["error"])
        self.assertEqual(
            (self.project / "config" / "settings.py").read_text(encoding="utf-8"),
            "OLD\n",
        )
        self.assertEqual(
            (self.project / "manage.py").read_text(encoding="utf-8"),
            "print('old')\n",
        )
        self.assertFalse((self.project / "new_only.py").exists())
        self.assertEqual(_values(self.project / "db.sqlite3"), ["original"])
        self.assertEqual(len(self._safety_backups()), 1)

    def test_wrapper_folder_inside_zip_is_supported(self):
        archive = self._zip(
            {
                "panel/manage.py": "print('new')\n",
                "panel/config/settings.py": "NEW\n",
            }
        )
        result = updater.update(
            archive, self.project, migrate_runner=_noop_migrate, log=lambda *_: None
        )
        self.assertTrue(result["ok"])
        self.assertEqual(
            (self.project / "config" / "settings.py").read_text(encoding="utf-8"),
            "NEW\n",
        )

    def test_zip_without_manage_py_is_rejected(self):
        archive = self._zip({"readme.txt": "hello"})
        with self.assertRaises(updater.UpdateError):
            updater.update(archive, self.project, migrate_runner=_noop_migrate)

    def test_zip_slip_is_rejected(self):
        archive = self.tmp / "evil.zip"
        with zipfile.ZipFile(archive, "w") as handle:
            handle.writestr("manage.py", "print('x')")
            handle.writestr("../evil.txt", "evil")
        with self.assertRaises(updater.UpdateError):
            updater.update(archive, self.project, migrate_runner=_noop_migrate)
        self.assertFalse((self.tmp / "evil.txt").exists())

    def test_is_protected_covers_nested_paths(self):
        for name in [
            "db.sqlite3",
            "db.sqlite3-wal",
            "data_input/x.csv",
            "backups/db_auto_1.sqlite3",
            "logs/panel.log",
            "local/secret_key.txt",
            "runtime/python.exe",
            "staticfiles/css/app.css",
            "sub/db.sqlite3",
        ]:
            with self.subTest(name=name):
                self.assertTrue(updater.is_protected(name))
        self.assertFalse(updater.is_protected("channels/views.py"))


class RestoreTests(SimpleTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panel_restore_test_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.backups = self.tmp / "backups"
        self.backups.mkdir()
        self.db = self.tmp / "db.sqlite3"
        _create_database(self.db, ["current"])

    def _backup(self, name: str, values: list[str]) -> Path:
        path = self.backups / name
        _create_database(path, values)
        return path

    def test_list_backups_orders_newest_first_and_labels_kind(self):
        first = self._backup("db_auto_20260101_100000.sqlite3", ["a"])
        second = self._backup("db_manual_20260102_100000.sqlite3", ["b"])
        (self.backups / "ignore.txt").write_text("x", encoding="utf-8")

        items = restore_tool.list_backups(self.backups)
        self.assertEqual([item["name"] for item in items], [second.name, first.name])
        self.assertEqual(items[0]["kind"], "manual")
        self.assertEqual(items[1]["kind"], "auto")

    def test_safety_backup_then_restore_replaces_the_database(self):
        target = self._backup("db_manual_20260101_100000.sqlite3", ["restored"])

        safety = restore_tool.safety_backup(self.db, self.backups)
        self.assertIsNotNone(safety)
        self.assertTrue(safety.name.startswith("db_manual_before_restore_"))
        self.assertEqual(_values(safety), ["current"])

        restore_tool.restore(target, self.db)
        self.assertEqual(_values(self.db), ["restored"])
        # The safety backup is still there and keeps the old data.
        self.assertEqual(_values(safety), ["current"])

    def test_restore_rejects_a_non_backup_name(self):
        bad = self.backups / "notes.txt"
        bad.write_text("x", encoding="utf-8")
        with self.assertRaises(ValueError):
            restore_tool.restore(bad, self.db)
