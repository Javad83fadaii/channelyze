"""Stage 6b tests for the category keyword workspace."""

from __future__ import annotations

import json
import tempfile
from io import BytesIO
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from channels.models import Channel
from core.text import normalize_fa

from .engine import categorize_channels
from .keyword_export import EXPORT_HEADERS
from .models import (
    CategorizationSettings,
    Category,
    ChannelCategory,
    Keyword,
)
from .scoring import STRENGTH_SCORES


def make_workbook(rows, headers=None) -> bytes:
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("فهرست کامل")
    sheet.append(headers or EXPORT_HEADERS)
    for row in rows:
        sheet.append(row)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def upload(data: bytes) -> SimpleUploadedFile:
    return SimpleUploadedFile(
        "keywords.xlsx",
        data,
        content_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
    )


class Stage6bBase(TestCase):
    def setUp(self):
        self.category = Category.objects.create(
            name="آموزشی", group="گروه آموزشی", color="#112233"
        )
        self.other = Category.objects.create(
            name="فروشگاهی", group="تجاری و فروش", color="#445566"
        )

    def keyword(self, phrase, category=None, scores=(6, 4, 2), **kwargs):
        name, bio, posts = scores
        return Keyword.objects.create(
            category=category or self.category,
            phrase=phrase,
            score_name=name,
            score_bio=bio,
            score_posts=posts,
            **kwargs,
        )

    def channel(self, channel_id, name=""):
        return Channel.objects.create(
            channel_id=channel_id,
            name=name,
            name_norm=normalize_fa(name),
        )

    def version(self) -> int:
        return CategorizationSettings.load().keywords_version


class WorkspaceRenderingTests(Stage6bBase):
    def test_accordion_groups_and_lazy_bodies(self):
        self.keyword("کلیدواژه_مخفی")
        self.keyword("ضعیف", scores=STRENGTH_SCORES["weak"])
        second = self.keyword("جریمه", scores=STRENGTH_SCORES["penalty"])
        self.keyword("خاموش", is_active=False)
        self.channel("c1")
        ChannelCategory.objects.create(
            channel=Channel.objects.get(channel_id="c1"),
            category=self.category,
            source=ChannelCategory.Source.NAME,
            score=6,
        )

        response = self.client.get(reverse("categories:workspace"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-category-id="%s"' % self.category.pk)
        self.assertContains(response, "گروه آموزشی")
        self.assertContains(response, "تجاری و فروش")
        # The initial page must not contain keyword rows; they load lazily.
        self.assertNotContains(response, "کلیدواژه_مخفی")
        self.assertContains(response, 'data-count="strong"')
        self.assertContains(response, 'data-count="inactive"')
        # Re-categorization is always reachable after keyword/category edits.
        self.assertContains(response, "دسته‌بندی مجدد")
        self.assertContains(
            response,
            'action="%s"' % reverse("categories:categorize_start"),
        )

        article = next(
            item
            for group in response.context["groups"]
            for item in group["categories"]
            if item.pk == self.category.pk
        )
        self.assertEqual(article.strong_count, 2)
        self.assertEqual(article.weak_count, 1)
        self.assertEqual(article.penalty_count, 1)
        self.assertEqual(article.inactive_count, 1)
        self.assertEqual(article.keyword_total, 4)
        self.assertEqual(article.channel_count, 1)
        self.assertTrue(second.category.is_commercial is False)

        lazy = self.client.get(
            reverse(
                "categories:workspace_category_keywords",
                args=[self.category.pk],
            )
        )
        self.assertEqual(lazy.status_code, 200)
        payload = lazy.json()
        self.assertEqual(payload["count"], 4)
        self.assertIn("کلیدواژه_مخفی", payload["html"])
        self.assertIn("data-keyword-id", payload["html"])

    def test_search_opens_matching_categories_and_highlights(self):
        self.keyword("آموزش خیاطی")
        self.keyword("آموزش آنلاین", category=self.other)
        self.keyword("فروشگاه")

        response = self.client.get(
            reverse("categories:workspace_search"), {"q": "آموزش"}
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["total"], 2)
        self.assertEqual(len(payload["groups"]), 2)
        html = "".join(group["html"] for group in payload["groups"])
        self.assertIn("<mark>آموزش</mark>", html)

    def test_type_inactive_mode_and_frequent_filters(self):
        strong = self.keyword("قوی")
        weak = self.keyword("ضعیف", scores=STRENGTH_SCORES["weak"])
        inactive = self.keyword("خاموش", is_active=False, match_mode="exact")
        custom = self.keyword("سفارشی", scores=(7, 3, 2))

        def ids(**params):
            response = self.client.get(
                reverse(
                    "categories:workspace_category_keywords",
                    args=[self.category.pk],
                ),
                params,
            )
            html = response.json()["html"]
            return {
                item.pk
                for item in (strong, weak, inactive, custom)
                if f'data-keyword-id="{item.pk}"' in html
            }

        self.assertEqual(ids(type="weak"), {weak.pk})
        self.assertEqual(ids(type="custom"), {custom.pk})
        self.assertEqual(ids(inactive="1"), {inactive.pk})
        self.assertEqual(ids(mode="exact"), {inactive.pk})

        for index in range(10):
            self.channel(f"freq-{index}")
        Keyword.objects.filter(pk=strong.pk).update(match_count=2)
        self.assertEqual(ids(frequent="1"), {strong.pk})

        response = self.client.post(
            reverse("categories:workspace_settings"),
            {"frequent_threshold": "50"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(CategorizationSettings.load().frequent_threshold, 50)
        self.assertEqual(ids(frequent="1"), set())


class WorkspaceMutationTests(Stage6bBase):
    def test_single_add_and_duplicate_message(self):
        CategorizationSettings.load()
        before = self.version()
        response = self.client.post(
            reverse("categories:workspace_keyword_add"),
            {
                "category": self.category.pk,
                "phrase": "آموزش خیاطی",
                "strength": "weak",
                "match_mode": "exact",
                "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 200)
        keyword = Keyword.objects.get(phrase="آموزش خیاطی")
        self.assertEqual(
            (keyword.score_name, keyword.score_bio, keyword.score_posts),
            STRENGTH_SCORES["weak"],
        )
        self.assertEqual(keyword.match_mode, "exact")
        self.assertTrue(keyword.is_active)
        self.assertEqual(self.version(), before + 1)

        duplicate = self.client.post(
            reverse("categories:workspace_keyword_add"),
            {
                "category": self.category.pk,
                "phrase": "آموزش  خیاطی",
                "strength": "strong",
                "match_mode": "prefix",
                "is_active": "on",
            },
        )
        self.assertEqual(duplicate.status_code, 400)
        payload = duplicate.json()
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["duplicates"], 1)
        self.assertIn("همین دسته", payload["message"])

    def test_bulk_add_reports_duplicates_and_invalid_lines(self):
        CategorizationSettings.load()
        self.keyword("تکراری")
        before = self.version()
        response = self.client.post(
            reverse("categories:workspace_keyword_bulk_add"),
            {
                "category": self.category.pk,
                "strength": "strong",
                "lines": "\n".join(
                    [
                        "تکراری",
                        "عطر | weak | exact",
                        "شکست | unknown",
                        "پیام | penalty",
                    ]
                ),
            },
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["created"], 2)
        self.assertEqual(payload["duplicates"], 1)
        self.assertEqual(payload["invalid"], 1)
        self.assertEqual(self.version(), before + 1)

        perfume = Keyword.objects.get(phrase="عطر")
        self.assertEqual(perfume.category, self.category)
        self.assertEqual(perfume.match_mode, "exact")
        self.assertEqual(perfume.score_name, 3)

    def test_inline_edit_move_toggle_and_delete(self):
        CategorizationSettings.load()
        keyword = self.keyword("قبلی")
        before = self.version()

        update = self.client.post(
            reverse("categories:workspace_keyword_update", args=[keyword.pk]),
            {
                "category": self.other.pk,
                "phrase": "بعدی",
                "match_mode": "contains",
                "score_name": "7",
                "score_bio": "3",
                "score_posts": "1",
                "is_active": "on",
            },
        )
        self.assertEqual(update.status_code, 200)
        self.assertTrue(update.json()["moved"])
        keyword.refresh_from_db()
        self.assertEqual(keyword.phrase, "بعدی")
        self.assertEqual(keyword.category, self.other)
        self.assertEqual(keyword.match_mode, "contains")
        self.assertEqual((keyword.score_name, keyword.score_bio, keyword.score_posts), (7, 3, 1))
        self.assertEqual(self.version(), before + 1)

        toggle = self.client.post(
            reverse("categories:workspace_keyword_toggle", args=[keyword.pk])
        )
        self.assertFalse(toggle.json()["is_active"])
        keyword.refresh_from_db()
        self.assertFalse(keyword.is_active)
        self.assertEqual(self.version(), before + 2)

        delete = self.client.post(
            reverse("categories:workspace_keyword_delete", args=[keyword.pk])
        )
        self.assertEqual(delete.status_code, 200)
        self.assertFalse(Keyword.objects.filter(pk=keyword.pk).exists())
        self.assertEqual(self.version(), before + 3)

    def test_bulk_actions_reuse_bulk_edit(self):
        CategorizationSettings.load()
        first = self.keyword("یک")
        second = self.keyword("دو")
        before = self.version()

        response = self.client.post(
            reverse("categories:keyword_bulk_edit"),
            {
                "selected": [first.pk, second.pk],
                "action": "strength",
                "strength": "penalty",
                "next": "workspace",
            },
        )
        self.assertRedirects(response, reverse("categories:workspace"))
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(
            (first.score_name, first.score_bio, first.score_posts), (-6, -4, 0)
        )
        self.assertEqual(self.version(), before + 1)

        response = self.client.post(
            reverse("categories:keyword_bulk_edit"),
            {
                "selected": [first.pk],
                "action": "delete",
                "next": "workspace",
            },
        )
        self.assertRedirects(response, reverse("categories:workspace"))
        self.assertFalse(Keyword.objects.filter(pk=first.pk).exists())
        self.assertTrue(Keyword.objects.filter(pk=second.pk).exists())
        self.assertEqual(self.version(), before + 2)


class ImportModeTests(Stage6bBase):
    def test_import_redirects_to_workspace_with_summary(self):
        self.keyword("همیشه", scores=STRENGTH_SCORES["strong"])
        self.keyword("تکراری", scores=STRENGTH_SCORES["strong"])
        data = make_workbook(
            [
                [1, "گروه آموزشی", "آموزشی", "قوی", "جدید", 6, 4, 2, "پیشوند", "بله"],
                [2, "گروه آموزشی", "آموزشی", "قوی", "همیشه", 6, 4, 2, "پیشوند", "بله"],
                [3, "گروه آموزشی", "آموزشی", "ضعیف", "تکراری", 3, 2, 1, "دقیق", "بله"],
                [4, "گروه آموزشی", "آموزشی", "قوی", "جدید", 6, 4, 2, "پیشوند", "بله"],
            ]
        )
        response = self.client.post(
            reverse("categories:keyword_import"), {"upload_file": upload(data)}
        )
        self.assertRedirects(
            response,
            reverse("categories:workspace"),
            fetch_redirect_response=False,
        )

        page = self.client.get(reverse("categories:workspace"))
        report = page.context["import_report"]
        self.assertEqual(report["mode"], "add")
        self.assertEqual(report["created"], 1)
        self.assertEqual(report["duplicates"], 3)
        self.assertEqual(report["unchanged"], 2)
        self.assertEqual(report["score_differences"], 1)
        self.assertContains(page, "نتیجه ایمپورت اکسل")
        self.assertContains(page, "بدون تغییر")

    def test_add_mode_never_overwrites_existing_scores(self):
        existing = self.keyword("کلید", scores=STRENGTH_SCORES["strong"])
        data = make_workbook(
            [
                [1, "گروه آموزشی", "آموزشی", "ضعیف", "کلید", 3, 2, 1, "دقیق", "خیر"],
            ]
        )
        response = self.client.post(
            reverse("categories:keyword_import"), {"upload_file": upload(data)}
        )
        self.assertRedirects(
            response,
            reverse("categories:workspace"),
            fetch_redirect_response=False,
        )
        existing.refresh_from_db()
        self.assertEqual(
            (existing.score_name, existing.score_bio, existing.score_posts), (6, 4, 2)
        )
        self.assertTrue(existing.is_active)
        self.assertEqual(Keyword.objects.filter(phrase="کلید").count(), 1)

        page = self.client.get(reverse("categories:workspace"))
        report = page.context["import_report"]
        self.assertEqual(report["created"], 0)
        self.assertEqual(report["duplicates"], 1)
        self.assertEqual(report["score_differences"], 1)

    def test_replace_requires_confirmation_and_keeps_categories(self):
        old = self.keyword("قدیمی", scores=STRENGTH_SCORES["strong"])
        channel = self.channel("c-keep")
        ChannelCategory.objects.create(
            channel=channel,
            category=self.category,
            source=ChannelCategory.Source.NAME,
            score=6,
        )
        data = make_workbook(
            [
                [1, "گروه آموزشی", "آموزشی", "ضعیف", "تازه", 3, 2, 1, "دقیق", "خیر"],
            ]
        )

        response = self.client.post(
            reverse("categories:keyword_import"),
            {"upload_file": upload(data), "mode": "replace"},
        )
        self.assertRedirects(
            response,
            reverse("categories:keyword_import"),
            fetch_redirect_response=False,
        )
        self.assertTrue(Keyword.objects.filter(pk=old.pk).exists())

        with tempfile.TemporaryDirectory() as directory:
            with override_settings(BACKUPS_DIR=Path(directory)):
                response = self.client.post(
                    reverse("categories:keyword_import"),
                    {
                        "upload_file": upload(data),
                        "mode": "replace",
                        "confirm_replace": "on",
                    },
                )
                self.assertRedirects(response, reverse("categories:workspace"))
                self.assertFalse(Keyword.objects.filter(pk=old.pk).exists())
                new = Keyword.objects.get(phrase="تازه")
                self.assertEqual(
                    (new.score_name, new.score_bio, new.score_posts), (3, 2, 1)
                )
                self.assertEqual(new.match_mode, "exact")
                self.assertFalse(new.is_active)
                # Categories and channel links survive a keyword replace.
                self.assertTrue(Category.objects.filter(pk=self.category.pk).exists())
                self.assertTrue(
                    ChannelCategory.objects.filter(
                        channel=channel, category=self.category
                    ).exists()
                )

                backups = list(Path(directory).glob("keywords-*.json"))
                self.assertEqual(len(backups), 1)
                payload = json.loads(backups[0].read_text(encoding="utf-8"))
                self.assertEqual(payload["keyword_count"], 1)
                self.assertEqual(payload["keywords"][0]["phrase"], "قدیمی")


class ExportRoundTripTests(Stage6bBase):
    def test_export_has_round_trip_columns_and_round_trips(self):
        self.keyword(
            "سفارشی",
            scores=(7, 3, 2),
            match_mode="contains",
            is_active=False,
        )
        self.keyword("قوی", scores=STRENGTH_SCORES["strong"])

        response = self.client.get(reverse("categories:workspace_export"))
        self.assertEqual(response.status_code, 200)
        content = b"".join(response.streaming_content)

        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
        sheet = workbook["فهرست کامل"]
        header = [cell for cell in next(sheet.iter_rows(values_only=True))]
        self.assertEqual(header, EXPORT_HEADERS)
        self.assertEqual(header[-2:], ["حالت تطبیق", "فعال"])
        workbook.close()

        Category.objects.all().delete()
        self.assertEqual(Keyword.objects.count(), 0)

        upload_file = SimpleUploadedFile(
            "roundtrip.xlsx",
            content,
            content_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
        )
        with tempfile.TemporaryDirectory() as directory:
            with override_settings(BACKUPS_DIR=Path(directory)):
                import_response = self.client.post(
                    reverse("categories:keyword_import"),
                    {
                        "upload_file": upload_file,
                        "mode": "replace",
                        "confirm_replace": "on",
                    },
                )
        self.assertRedirects(import_response, reverse("categories:workspace"))

        restored = {
            (
                keyword.category.name,
                keyword.category.group,
                keyword.phrase,
                keyword.score_name,
                keyword.score_bio,
                keyword.score_posts,
                keyword.match_mode,
                keyword.is_active,
            )
            for keyword in Keyword.objects.select_related("category")
        }
        self.assertEqual(
            restored,
            {
                ("آموزشی", "گروه آموزشی", "سفارشی", 7, 3, 2, "contains", False),
                ("آموزشی", "گروه آموزشی", "قوی", 6, 4, 2, "prefix", True),
            },
        )


class VersionCounterTests(Stage6bBase):
    def setUp(self):
        super().setUp()
        CategorizationSettings.objects.update_or_create(
            pk=1, defaults={"keywords_version": 0, "categorized_version": 0}
        )

    def test_every_change_increments_keywords_version(self):
        self.keyword("اول")
        self.assertEqual(self.version(), 1)

        self.client.post(
            reverse("categories:workspace_keyword_add"),
            {
                "category": self.category.pk,
                "phrase": "دوم",
                "strength": "strong",
                "match_mode": "prefix",
                "is_active": "on",
            },
        )
        self.assertEqual(self.version(), 2)

        keyword = Keyword.objects.get(phrase="دوم")
        self.client.post(
            reverse("categories:workspace_keyword_update", args=[keyword.pk]),
            {
                "category": self.category.pk,
                "phrase": "دوم ویرایش",
                "match_mode": "prefix",
                "score_name": "6",
                "score_bio": "4",
                "score_posts": "2",
                "is_active": "on",
            },
        )
        self.assertEqual(self.version(), 3)

        self.client.post(
            reverse("categories:workspace_keyword_toggle", args=[keyword.pk])
        )
        self.assertEqual(self.version(), 4)

        self.client.post(
            reverse("categories:keyword_bulk_edit"),
            {
                "selected": [keyword.pk],
                "action": "score_posts",
                "score_posts": "1",
                "next": "workspace",
            },
        )
        self.assertEqual(self.version(), 5)

        self.client.post(
            reverse("categories:workspace_keyword_bulk_add"),
            {
                "category": self.category.pk,
                "lines": "سوم",
                "strength": "weak",
            },
        )
        self.assertEqual(self.version(), 6)

        data = make_workbook(
            [[1, "گروه آموزشی", "آموزشی", "قوی", "چهارم", 6, 4, 2, "پیشوند", "بله"]]
        )
        self.client.post(
            reverse("categories:keyword_import"), {"upload_file": upload(data)}
        )
        self.assertEqual(self.version(), 7)

        self.client.post(
            reverse("categories:workspace_keyword_delete", args=[keyword.pk])
        )
        self.assertEqual(self.version(), 8)

        other = Keyword.objects.get(phrase="چهارم")
        self.client.post(
            reverse("categories:keyword_bulk_edit"),
            {
                "selected": [other.pk],
                "action": "delete",
                "next": "workspace",
            },
        )
        self.assertEqual(self.version(), 9)

    def test_full_categorization_stores_categorized_version(self):
        self.keyword("فروش")
        before = self.version()
        report = categorize_channels()
        self.assertEqual(report.total_channels, 0)
        settings = CategorizationSettings.load()
        self.assertEqual(settings.categorized_version, before)
        self.assertFalse(
            settings.keywords_version != settings.categorized_version
        )

        self.keyword("بعد")
        settings.refresh_from_db()
        self.assertEqual(settings.keywords_version, before + 1)
        self.assertNotEqual(
            settings.keywords_version, settings.categorized_version
        )

    def test_stale_banner_on_workspace_categories_and_channels(self):
        CategorizationSettings.objects.update(
            keywords_version=5, categorized_version=4
        )
        phrase = "کلیدواژه‌ها بعد از آخرین دسته‌بندی تغییر کرده‌اند"
        for url in (
            reverse("categories:workspace"),
            reverse("categories:list"),
            reverse("channels:list"),
        ):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, phrase)
            self.assertContains(response, "دسته‌بندی مجدد")
