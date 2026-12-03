"""Tests for the preview_normalize management command."""

from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings


def run_command(**options) -> str:
    out = StringIO()
    call_command("preview_normalize", stdout=out, stderr=StringIO(), **options)
    return out.getvalue()


class PreviewNormalizeCommandTests(SimpleTestCase):
    def test_shows_original_and_normalized_side_by_side(self):
        output = run_command(rows=3, seed=7)
        self.assertIn("اصل", output)
        self.assertIn("نرمال", output)
        self.assertIn("[1]", output)
        self.assertIn("[3]", output)
        self.assertNotIn("[4]", output)

    def test_same_seed_gives_the_same_rows(self):
        self.assertEqual(run_command(rows=4, seed=11), run_command(rows=4, seed=11))

    def test_normalized_line_is_actually_normalized(self):
        from core.text import normalize_fa

        output = run_command(rows=10, seed=3)
        normalized_lines = [
            line.split("نرمال :", 1)[1].strip()
            for line in output.splitlines()
            if "نرمال :" in line
        ]
        self.assertTrue(normalized_lines)
        for line in normalized_lines:
            without_ellipsis = line.rstrip("…").strip()
            self.assertEqual(normalize_fa(without_ellipsis), without_ellipsis)

    def test_missing_sample_file_raises_command_error(self):
        with TemporaryDirectory() as tmp, override_settings(DATA_INPUT_DIR=Path(tmp)):
            with self.assertRaises(CommandError):
                run_command(rows=3)

    def test_empty_sample_file_raises_command_error(self):
        with TemporaryDirectory() as tmp:
            sample = Path(tmp) / "sample_200.csv"
            sample.write_text("شناسه کانال\n", encoding="utf-8-sig")
            with override_settings(DATA_INPUT_DIR=Path(tmp)):
                with self.assertRaises(CommandError):
                    run_command(rows=3)
