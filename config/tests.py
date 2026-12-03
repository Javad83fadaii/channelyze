"""Smoke tests for the stage-1 pages."""

from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse


class PageTests(TestCase):
    """Every sidebar page must render in the base RTL layout."""

    pages = [
        "dashboard",
        "channels:list",
        "categories:list",
        "importer:index",
        "admins",
    ]

    def test_pages_load(self):
        for name in self.pages:
            with self.subTest(page=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'dir="rtl"')
                self.assertContains(response, 'lang="fa"')
                self.assertContains(response, "پنل تحلیل کانال‌ها")

    def test_sidebar_has_all_sections(self):
        response = self.client.get(reverse("dashboard"))
        for label in ["داشبورد", "کانال‌ها", "دسته‌ها و کلیدواژه‌ها", "ایمپورت", "ادمین‌ها"]:
            self.assertContains(response, label)


class AssetTests(SimpleTestCase):
    """Fonts must be local files inside the project."""

    def test_persian_font_exists(self):
        font = Path(settings.BASE_DIR) / "static" / "fonts" / "Vazirmatn-Regular.woff2"
        self.assertTrue(font.exists(), "فونت فارسی پیدا نشد")


class DataFolderTests(SimpleTestCase):
    """The input and backup folders must exist next to the project."""

    def test_folders_exist(self):
        self.assertTrue(Path(settings.DATA_INPUT_DIR).is_dir())
        self.assertTrue(Path(settings.BACKUPS_DIR).is_dir())
