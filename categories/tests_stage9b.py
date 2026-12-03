"""Stage 9b: unified category/keyword workspace behaviour."""

from __future__ import annotations

import time
from pathlib import Path

from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from channels.models import Channel
from core.text import normalize_fa

from .models import Category, ChannelCategory, Keyword


class WorkspaceTestBase(TestCase):
    def setUp(self):
        self._settings = override_settings(CATEGORIZATION_SYNC_JOBS=True)
        self._settings.enable()
        self.addCleanup(self._settings.disable)
        self.category = Category.objects.create(
            name="آموزشی", group="گروه آموزشی", color="#112233"
        )
        self.other = Category.objects.create(
            name="فروشگاهی", group="تجارت", color="#445566"
        )

    def channel(self, channel_id, name=""):
        return Channel.objects.create(
            channel_id=channel_id,
            name=name,
            name_norm=normalize_fa(name),
        )

    def link(self, channel, category, source_type="auto", is_excluded=False):
        return ChannelCategory.objects.create(
            channel=channel,
            category=category,
            score=6,
            source=ChannelCategory.Source.NAME,
            source_type=source_type,
            matched_keywords=["تست"],
            rank=1,
            level=ChannelCategory.Level.STRONG,
            is_excluded=is_excluded,
        )


class CategoryInlineTests(WorkspaceTestBase):
    def test_rename_category_inline(self):
        response = self.client.post(
            reverse("categories:workspace_category_rename", args=[self.category.pk]),
            {"name": "آموزش تخصصی"},
        )
        self.assertEqual(response.status_code, 200)
        self.category.refresh_from_db()
        self.assertEqual(self.category.name, "آموزش تخصصی")

    def test_rename_rejects_duplicate_and_empty_names(self):
        duplicate = self.client.post(
            reverse("categories:workspace_category_rename", args=[self.category.pk]),
            {"name": self.other.name},
        )
        self.assertEqual(duplicate.status_code, 400)
        empty = self.client.post(
            reverse("categories:workspace_category_rename", args=[self.category.pk]),
            {"name": "   "},
        )
        self.assertEqual(empty.status_code, 400)

    def test_delete_preview_reports_impact(self):
        auto_channel = self.channel("auto")
        manual_channel = self.channel("manual")
        self.link(auto_channel, self.category)
        self.link(manual_channel, self.category, source_type="manual")
        Keyword.objects.create(category=self.category, phrase="آموزش")

        response = self.client.get(
            reverse(
                "categories:workspace_category_delete_preview",
                args=[self.category.pk],
            )
        )
        self.assertEqual(response.status_code, 200)
        impact = response.json()["impact"]
        self.assertEqual(impact["keyword_count"], 1)
        self.assertEqual(impact["auto_links"], 1)
        self.assertEqual(impact["manual_links"], 1)

    def test_delete_with_manual_records_needs_separate_confirmation(self):
        channel = self.channel("manual")
        self.link(channel, self.category, source_type="manual")

        refused = self.client.post(
            reverse("categories:workspace_category_delete", args=[self.category.pk])
        )
        self.assertEqual(refused.status_code, 409)
        self.assertTrue(refused.json()["needs_manual_confirmation"])
        self.assertTrue(Category.objects.filter(pk=self.category.pk).exists())

        confirmed = self.client.post(
            reverse("categories:workspace_category_delete", args=[self.category.pk]),
            {"confirm_manual": "on"},
        )
        self.assertEqual(confirmed.status_code, 200)
        self.assertFalse(Category.objects.filter(pk=self.category.pk).exists())

    def test_delete_can_deactivate_instead(self):
        Keyword.objects.create(category=self.category, phrase="آموزش")
        response = self.client.post(
            reverse("categories:workspace_category_delete", args=[self.category.pk]),
            {"deactivate": "on"},
        )
        self.assertEqual(response.status_code, 200)
        self.category.refresh_from_db()
        self.assertFalse(self.category.is_active)
        self.assertTrue(Keyword.objects.filter(category=self.category).exists())

    def test_merge_moves_keywords_and_links_and_dedupes(self):
        Keyword.objects.create(category=self.category, phrase="مشترک")
        Keyword.objects.create(category=self.category, phrase="فقط منبع")
        Keyword.objects.create(category=self.other, phrase="مشترک")

        same_channel = self.channel("same")
        source_channel = self.channel("source")
        self.link(same_channel, self.category)
        self.link(same_channel, self.other)
        self.link(source_channel, self.category)

        response = self.client.post(
            reverse("categories:workspace_category_merge", args=[self.category.pk]),
            {"target": self.other.pk},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["moved_keywords"], 1)
        self.assertEqual(payload["duplicate_keywords"], 1)
        self.assertEqual(payload["moved_links"], 1)
        self.assertEqual(payload["duplicate_links"], 1)
        self.assertFalse(Category.objects.filter(pk=self.category.pk).exists())
        self.assertTrue(
            Keyword.objects.filter(
                category=self.other, phrase_norm=normalize_fa("فقط منبع")
            ).exists()
        )
        self.assertEqual(
            ChannelCategory.objects.filter(category=self.other).count(), 2
        )

    def test_group_rename_applies_to_every_category(self):
        extra = Category.objects.create(name="خبری", group="گروه آموزشی")
        response = self.client.post(
            reverse("categories:workspace_group_rename"),
            {"old": "گروه آموزشی", "new": "گروه آموزش"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["updated"], 2)
        for category in (self.category, extra):
            category.refresh_from_db()
            self.assertEqual(category.group, "گروه آموزش")
        self.other.refresh_from_db()
        self.assertEqual(self.other.group, "تجارت")


class KeywordWorkspaceTests(WorkspaceTestBase):
    def test_quick_add_creates_keyword_and_returns_counts(self):
        response = self.client.post(
            reverse("categories:workspace_keyword_add"),
            {
                "category": self.category.pk,
                "phrase": "خیاطی",
                "match_mode": "prefix",
                "strength": "weak",
                "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        keyword = Keyword.objects.get(category=self.category, phrase="خیاطی")
        self.assertEqual(keyword.score_posts, 1)
        self.assertEqual(payload["counts"]["categories"][str(self.category.pk)]["total"], 1)

    def test_category_rows_expose_quick_add_and_advanced_view(self):
        Keyword.objects.create(category=self.category, phrase="خیاطی")
        response = self.client.get(
            reverse(
                "categories:workspace_category_keywords",
                args=[self.category.pk],
            )
        )
        self.assertEqual(response.status_code, 200)
        html = response.json()["html"]
        self.assertIn("kw-quick-add", html)
        self.assertIn("نمای پیشرفته", html)
        self.assertIn("kw-adv", html)
        self.assertIn("تعداد کانال", html)

    def test_advanced_and_density_preferences_are_persisted(self):
        source = (
            Path(__file__).resolve().parent.parent
            / "static"
            / "js"
            / "workspace.js"
        ).read_text(encoding="utf-8")
        self.assertIn("ws-advanced-view", source)
        self.assertIn('localStorage.setItem("ws-advanced-view"', source)
        self.assertIn("ws-density", source)
        self.assertIn("data-density", source)

    def test_workspace_search_filters_by_type_and_status(self):
        strong = Keyword.objects.create(category=self.category, phrase="قوی‌تست")
        Keyword.objects.create(
            category=self.category, phrase="ضعیف‌تست", score_name=0, score_bio=0, score_posts=0
        )
        inactive = Keyword.objects.create(
            category=self.category, phrase="غیرفعال‌تست", is_active=False
        )

        response = self.client.get(
            reverse("categories:workspace_search"), {"q": "تست", "type": "strong"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(strong.phrase, response.json()["groups"][0]["html"])
        self.assertNotIn("ضعیف‌تست", response.json()["groups"][0]["html"])

        inactive_response = self.client.get(
            reverse("categories:workspace_search"), {"inactive": "1"}
        )
        html = inactive_response.json()["groups"][0]["html"]
        self.assertIn(inactive.phrase, html)
        self.assertNotIn(strong.phrase, html)


class WorkspaceRedirectTests(WorkspaceTestBase):
    def test_old_keyword_table_redirects_to_workspace(self):
        response = self.client.get(reverse("categories:keywords"), {"q": "تست"})
        self.assertRedirects(
            response,
            f"{reverse('categories:workspace')}?q=%D8%AA%D8%B3%D8%AA",
        )

    def test_keyword_import_get_opens_workspace_drawer(self):
        response = self.client.get(reverse("categories:keyword_import"))
        self.assertRedirects(
            response, f"{reverse('categories:workspace')}?panel=import"
        )

    def test_settings_get_opens_workspace_drawer(self):
        response = self.client.get(reverse("categories:settings_edit"))
        self.assertRedirects(
            response, f"{reverse('categories:workspace')}?panel=settings"
        )

    def test_category_list_is_the_workspace(self):
        response = self.client.get(reverse("categories:list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="workspace"')
        self.assertContains(response, "دسته‌ها و کلیدواژه‌ها")

    def test_preview_get_opens_workspace_preview_drawer(self):
        response = self.client.get(reverse("categories:preview"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="ws-drawer"')
        self.assertContains(response, 'data-panel="preview"')


class LargeExportJobTests(TransactionTestCase):
    reset_sequences = True

    def test_background_csv_export_reaches_done(self):
        channels = [
            Channel.objects.create(
                channel_id=f"export-{index}",
                name=f"کانال {index}",
                name_norm=normalize_fa(f"کانال {index}"),
            )
            for index in range(3)
        ]
        response = self.client.post(
            reverse("channels:export_job_start"),
            {"fmt": "csv", "query": ""},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["total"], len(channels))

        status_url = payload["status_url"]
        for _ in range(100):
            status = self.client.get(status_url).json()
            if status["job"]["status"] in {"done", "failed"}:
                break
            time.sleep(0.05)
        self.assertEqual(status["job"]["status"], "done")
        self.assertEqual(status["job"]["progress"], 100)

        download = self.client.get(payload["download_url"])
        self.assertEqual(download.status_code, 200)
        body = b"".join(download.streaming_content)
        self.assertIn("نام".encode("utf-8"), body)
