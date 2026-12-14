"""Smoke tests for the delivery-stage pages and routing."""

from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse


class PageTests(TestCase):
    """Every sidebar page must render in the base RTL layout."""

    pages = [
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

    def test_sidebar_has_delivery_sections_without_dashboard(self):
        response = self.client.get(reverse("channels:list"))
        for label in ["کانال‌ها", "دسته‌ها و کلیدواژه‌ها", "ایمپورت", "ادمین‌ها"]:
            self.assertContains(response, label)
        self.assertNotContains(response, "داشبورد")

    def test_home_and_dashboard_redirect_to_channels(self):
        channels_url = reverse("channels:list")
        for name in ("home", "dashboard"):
            with self.subTest(name=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, channels_url)

    def test_version_is_in_the_sidebar_footer(self):
        response = self.client.get(reverse("channels:list"))
        self.assertContains(response, "sidebar-version")
        self.assertContains(response, settings.PANEL_VERSION)

    def test_healthz_marks_the_panel(self):
        response = self.client.get(reverse("healthz"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["app"], "channel-panel")
        self.assertEqual(response.json()["version"], settings.PANEL_VERSION)

    def test_persian_404_page(self):
        response = self.client.get("/this-page-does-not-exist/")
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "صفحه پیدا نشد", status_code=404)
        self.assertContains(response, "بازگشت به کانال‌ها", status_code=404)

    def test_persian_500_page(self):
        from config.views import server_error

        response = server_error(request=None)
        self.assertEqual(response.status_code, 500)
        self.assertIn("خطایی رخ داد", response.content.decode("utf-8"))

    def test_dashboard_template_was_deleted(self):
        template = Path(settings.BASE_DIR) / "templates" / "dashboard.html"
        self.assertFalse(template.exists())


class DeliverySettingsTests(SimpleTestCase):
    def test_debug_is_off_and_only_local_hosts_are_allowed(self):
        self.assertFalse(settings.DEBUG)
        # The test runner adds "testserver" to ALLOWED_HOSTS itself.
        hosts = set(settings.ALLOWED_HOSTS) - {"testserver"}
        self.assertEqual(hosts, {"127.0.0.1", "localhost"})

    def test_secret_key_is_persisted_outside_settings(self):
        key_file = Path(settings.BASE_DIR) / "local" / "secret_key.txt"
        self.assertTrue(key_file.is_file())
        self.assertEqual(
            key_file.read_text(encoding="utf-8").strip(), settings.SECRET_KEY
        )
        self.assertGreaterEqual(len(settings.SECRET_KEY), 32)

    def test_backup_and_disk_defaults(self):
        self.assertEqual(settings.BACKUP_RETENTION, 3)
        self.assertEqual(settings.BACKUP_SIZE_WARNING_BYTES, 5 * 1024**3)
        self.assertEqual(settings.IMPORT_DISK_SPACE_FACTOR, 3)

    def test_errors_are_logged_with_rotation_inside_logs(self):
        handler = settings.LOGGING["handlers"]["file"]
        self.assertEqual(handler["maxBytes"], 1024 * 1024)
        self.assertEqual(handler["backupCount"], 3)
        self.assertEqual(
            Path(handler["filename"]).parent, Path(settings.LOGS_DIR)
        )


class StaticServingTests(TestCase):
    """The delivery mode runs with DEBUG=False and still serves static files."""

    def test_css_is_served_without_debug(self):
        self.assertFalse(settings.DEBUG)
        response = self.client.get("/static/css/app.css")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/css", response["Content-Type"])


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
