"""Tests for the category/keyword management UI (stage 5)."""

from pathlib import Path

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from channels.models import Channel
from core.text import normalize_fa

from .models import (
    CategorizationJob,
    CategorizationSettings,
    Category,
    ChannelCategory,
    Keyword,
)

XLSX = Path(settings.DATA_INPUT_DIR) / "keywords_organized.xlsx"


class UiTestBase(TestCase):
    def setUp(self):
        self._settings = override_settings(CATEGORIZATION_SYNC_JOBS=True)
        self._settings.enable()
        self.addCleanup(self._settings.disable)
        self.category = Category.objects.create(name="فروشگاهی", color="#112233")

    def channel(self, channel_id, name="", bio="", posts=None):
        channel = Channel.objects.create(
            channel_id=channel_id,
            name=name,
            name_norm=normalize_fa(name),
            bio=bio,
            bio_norm=normalize_fa(bio),
        )
        return channel


class CategoryUiTests(UiTestBase):
    def test_list_shows_counts(self):
        Keyword.objects.create(category=self.category, phrase="فروش")
        channel = self.channel("listed")
        ChannelCategory.objects.create(
            channel=channel,
            category=self.category,
            score=3,
            source=ChannelCategory.Source.NAME,
        )

        response = self.client.get(reverse("categories:list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "فروشگاهی")
        category = response.context["categories"][0]
        self.assertEqual(category.keyword_count, 1)
        self.assertEqual(category.live_channel_count, 1)

    def test_workspace_switches_have_labels_and_counter_legend(self):
        response = self.client.get(reverse("categories:list"))
        self.assertContains(response, "switch-label")
        self.assertContains(response, '<span class="switch-label">تجاری</span>', html=False)
        self.assertContains(response, '<span class="switch-label">فعال</span>', html=False)
        self.assertContains(response, 'title="تجاری:')
        self.assertContains(response, 'title="فعال:')
        self.assertContains(response, "راهنمای نشانگرها")
        self.assertContains(response, "کلیدواژه‌های با امتیاز بالا")
        self.assertContains(response, "کلیدواژه‌های با امتیاز منفی")
        self.assertContains(response, "تعداد کانال‌های دارای این دسته")

    def test_add_category(self):
        response = self.client.post(
            reverse("categories:category_add"),
            {"name": "دسته تازه", "color": "#00aa00", "is_active": "on"},
        )
        self.assertRedirects(response, reverse("categories:list"))
        self.assertTrue(Category.objects.filter(name="دسته تازه").exists())

    def test_edit_category_name_and_color(self):
        response = self.client.post(
            reverse("categories:category_edit", args=[self.category.pk]),
            {"name": "نام تازه", "color": "#abcdef", "is_active": "on"},
        )
        self.assertRedirects(response, reverse("categories:list"))
        self.category.refresh_from_db()
        self.assertEqual(self.category.name, "نام تازه")
        self.assertEqual(self.category.color, "#abcdef")

    def test_toggle_category(self):
        self.client.post(reverse("categories:category_toggle", args=[self.category.pk]))
        self.category.refresh_from_db()
        self.assertFalse(self.category.is_active)

    def test_delete_requires_confirmation_page_then_deletes(self):
        response = self.client.get(
            reverse("categories:category_delete", args=[self.category.pk])
        )
        self.assertContains(response, "قابل بازگشت نیست")
        self.assertTrue(Category.objects.filter(pk=self.category.pk).exists())

        self.client.post(reverse("categories:category_delete", args=[self.category.pk]))
        self.assertFalse(Category.objects.filter(pk=self.category.pk).exists())

    def test_list_offers_the_real_xlsx_for_import(self):
        if not XLSX.is_file():
            self.skipTest("فایل اکسل نمونه موجود نیست")
        response = self.client.get(reverse("categories:list"))
        self.assertContains(response, "keywords_organized.xlsx")

    def test_settings_are_editable(self):
        response = self.client.post(
            reverse("categories:settings_edit"),
            {
                "min_score": 4,
                "posts_cap": 8,
                "posts_only_min_score": 7,
                "strong_score": 9,
                "relative_cutoff": 55,
                "max_categories": 2,
                "post_limit": 3,
            },
        )
        self.assertRedirects(response, reverse("categories:list"))
        settings_obj = CategorizationSettings.load()
        self.assertEqual(settings_obj.min_score, 4)
        self.assertEqual(settings_obj.posts_cap, 8)
        self.assertEqual(settings_obj.posts_only_min_score, 7)
        self.assertEqual(settings_obj.strong_score, 9)
        self.assertEqual(settings_obj.relative_cutoff, 55)
        self.assertEqual(settings_obj.max_categories, 2)
        self.assertEqual(settings_obj.post_limit, 3)

    def test_commercial_flag_is_editable_and_recomputes_is_shop(self):
        channel = self.channel("shop_flag")
        ChannelCategory.objects.create(
            channel=channel,
            category=self.category,
            score=6,
            source=ChannelCategory.Source.NAME,
        )

        response = self.client.post(
            reverse("categories:category_edit", args=[self.category.pk]),
            {
                "name": self.category.name,
                "color": self.category.color,
                "is_commercial": "on",
                "is_active": "on",
            },
        )

        self.assertRedirects(response, reverse("categories:list"))
        self.category.refresh_from_db()
        channel.refresh_from_db()
        self.assertTrue(self.category.is_commercial)
        self.assertTrue(channel.is_shop)


class PreviewUiTests(UiTestBase):
    def test_preview_page_loads(self):
        response = self.client.get(reverse("categories:preview"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "پیش‌نمایش")
        self.assertContains(response, "هیستوگرام")

    def test_preview_post_does_not_save_settings_or_links(self):
        Keyword.objects.create(
            category=self.category,
            phrase="فروش",
            score_name=6,
            score_bio=4,
            score_posts=2,
        )
        self.channel("preview_channel", name="فروش")
        before = CategorizationSettings.load()

        response = self.client.post(
            reverse("categories:preview"),
            {
                "min_score": 9,
                "posts_cap": 6,
                "posts_only_min_score": 6,
                "strong_score": 6,
                "relative_cutoff": 80,
                "max_categories": 1,
                "post_limit": 1,
                "sample_size": 100,
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "این پیش‌نمایش فقط در حافظه")
        after = CategorizationSettings.load()
        self.assertEqual(after.min_score, before.min_score)
        self.assertEqual(after.relative_cutoff, before.relative_cutoff)
        self.assertEqual(after.max_categories, before.max_categories)
        self.assertEqual(ChannelCategory.objects.count(), 0)
        self.assertEqual(response.context["preview"].settings["min_score"], 9)

    def test_preview_shows_level_and_shop_flag(self):
        commercial = Category.objects.create(
            name="فروشگاهی/تجاری", is_commercial=True
        )
        Keyword.objects.create(
            category=commercial,
            phrase="فروشگاه",
            match_mode=Keyword.MatchMode.PREFIX,
            score_name=6,
            score_bio=4,
            score_posts=2,
        )
        self.channel("preview_shop", name="فروشگاهی")

        response = self.client.get(reverse("categories:preview"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "فروشگاهی")
        self.assertContains(response, "قوی")
        preview = response.context["preview"]
        self.assertEqual(preview.shops, 1)
        self.assertEqual(preview.strong_links, 1)
        self.assertEqual(preview.probable_links, 0)


class KeywordUiTests(UiTestBase):
    def setUp(self):
        super().setUp()
        self.other = Category.objects.create(name="خبری")

    def test_keyword_list_search_and_filter(self):
        Keyword.objects.create(category=self.category, phrase="فروش لباس")
        Keyword.objects.create(category=self.other, phrase="خبر فوری")

        response = self.client.get(
            reverse("categories:keywords"), {"q": "لباس"}, follow=True
        )
        self.assertContains(response, "فروش لباس")
        self.assertNotContains(response, "خبر فوری")

        response = self.client.get(
            reverse("categories:keywords"),
            {"category": self.other.pk},
            follow=True,
        )
        self.assertContains(response, "خبر فوری")
        self.assertNotContains(response, "فروش لباس")

    def test_add_single_keyword(self):
        response = self.client.post(
            reverse("categories:keyword_add"),
            {
                "category": self.category.pk,
                "phrase": "پوشاک",
                "strength": "penalty",
                "score_name": -6,
                "score_bio": -4,
                "score_posts": 0,
                "match_mode": "exact",
                "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        keyword = Keyword.objects.get(phrase="پوشاک")
        self.assertEqual(
            (keyword.score_name, keyword.score_bio, keyword.score_posts),
            (-6, -4, 0),
        )
        self.assertEqual(keyword.match_mode, "exact")

    def test_duplicate_keyword_is_rejected(self):
        Keyword.objects.create(category=self.category, phrase="پوشاک")
        self.client.post(
            reverse("categories:keyword_add"),
            {
                "category": self.category.pk,
                "phrase": "پوشاک",
                "weight": 1,
                "match_mode": "contains",
                "is_active": "on",
            },
        )
        self.assertEqual(Keyword.objects.filter(category=self.category).count(), 1)

    def test_bulk_add_with_duplicates_and_invalid_lines(self):
        Keyword.objects.create(category=self.category, phrase="موجود")
        response = self.client.post(
            reverse("categories:keyword_bulk_add"),
            {
                "category": self.category.pk,
                "strength": "strong",
                "lines": (
                    "موجود\n"
                    "جدید | weak | exact\n"
                    "نامعتبر | x\n\n"
                    "دیگری | penalty"
                ),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            set(
                Keyword.objects.filter(category=self.category).values_list(
                    "phrase", flat=True
                )
            ),
            {"موجود", "جدید", "دیگری"},
        )
        new_keyword = Keyword.objects.get(phrase="جدید")
        self.assertEqual(new_keyword.match_mode, Keyword.MatchMode.EXACT)
        self.assertEqual(
            (new_keyword.score_name, new_keyword.score_bio, new_keyword.score_posts),
            (3, 2, 1),
        )
        penalty = Keyword.objects.get(phrase="دیگری")
        self.assertEqual(
            (penalty.score_name, penalty.score_bio, penalty.score_posts),
            (-6, -4, 0),
        )

    def test_edit_moves_keyword_to_another_category(self):
        keyword = Keyword.objects.create(category=self.category, phrase="انتقالی")
        response = self.client.post(
            reverse("categories:keyword_edit", args=[keyword.pk]),
            {
                "category": self.other.pk,
                "phrase": "انتقالی",
                "strength": "penalty",
                "score_name": -6,
                "score_bio": -4,
                "score_posts": 0,
                "match_mode": "exact",
                "is_active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        keyword.refresh_from_db()
        self.assertEqual(keyword.category, self.other)
        self.assertEqual(
            (keyword.score_name, keyword.score_bio, keyword.score_posts),
            (-6, -4, 0),
        )
        self.assertEqual(keyword.match_mode, "exact")

    def test_toggle_and_delete_keyword(self):
        keyword = Keyword.objects.create(category=self.category, phrase="حذفی")
        self.client.post(reverse("categories:keyword_toggle", args=[keyword.pk]))
        keyword.refresh_from_db()
        self.assertFalse(keyword.is_active)

        self.client.post(reverse("categories:keyword_delete", args=[keyword.pk]))
        self.assertFalse(Keyword.objects.filter(pk=keyword.pk).exists())

    def test_import_from_uploaded_xlsx(self):
        if not XLSX.is_file():
            self.skipTest("فایل اکسل نمونه موجود نیست")
        upload = SimpleUploadedFile(
            "keywords.xlsx",
            XLSX.read_bytes(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response = self.client.post(
            reverse("categories:keyword_import"), {"upload_file": upload}
        )
        self.assertRedirects(response, reverse("categories:workspace"))
        self.assertEqual(Keyword.objects.count(), 568)

    def test_import_from_data_input_selection(self):
        if not XLSX.is_file():
            self.skipTest("فایل اکسل نمونه موجود نیست")
        response = self.client.post(
            reverse("categories:keyword_import"),
            {"file_name": "keywords_organized.xlsx"},
        )
        self.assertRedirects(response, reverse("categories:workspace"))
        self.assertEqual(Keyword.objects.count(), 568)


class CategorizationUiTests(UiTestBase):
    def test_start_job_runs_inline_and_reports(self):
        Keyword.objects.create(
            category=self.category,
            phrase="فروش",
            score_name=6,
            score_bio=4,
            score_posts=2,
        )
        self.channel("job_channel", name="فروش")

        response = self.client.post(reverse("categories:categorize_start"), {})

        job = CategorizationJob.objects.get()
        self.assertRedirects(response, reverse("categories:job", args=[job.pk]))
        self.assertEqual(job.status, CategorizationJob.Status.DONE)
        self.assertEqual(job.progress, 100)
        self.assertEqual(job.categorized, 1)
        self.assertEqual(job.links_created, 1)

        status = self.client.get(reverse("categories:job_status", args=[job.pk])).json()
        self.assertEqual(status["status"], "done")
        self.assertEqual(status["counters"]["categorized"], 1)

    def test_only_uncategorized_checkbox(self):
        Keyword.objects.create(
            category=self.category,
            phrase="فروش",
            score_name=6,
            score_bio=4,
            score_posts=2,
        )
        linked = self.channel("already", name="فروش")
        ChannelCategory.objects.create(
            channel=linked,
            category=self.category,
            score=1,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.MANUAL,
        )

        self.client.post(
            reverse("categories:categorize_start"), {"only_uncategorized": "on"}
        )
        job = CategorizationJob.objects.get()
        self.assertTrue(job.only_uncategorized)
        self.assertEqual(job.total_channels, 0)

    def test_second_job_is_refused_while_one_runs(self):
        CategorizationJob.objects.create(status=CategorizationJob.Status.RUNNING)
        response = self.client.post(reverse("categories:categorize_start"), {})
        self.assertRedirects(response, reverse("categories:list"))
        self.assertEqual(CategorizationJob.objects.count(), 1)


class ExclusionUiTests(UiTestBase):
    def test_exclude_and_remove(self):
        channel = self.channel("excluded_one", name="فروش")

        response = self.client.post(
            reverse("categories:exclude"),
            {"channel_id": "@excluded_one", "category": self.category.pk},
        )
        self.assertRedirects(response, reverse("categories:list"))
        link = ChannelCategory.objects.get(channel=channel, category=self.category)
        self.assertTrue(link.is_excluded)
        self.assertEqual(link.source_type, ChannelCategory.SourceType.MANUAL)

        self.client.post(reverse("categories:remove_exclusion", args=[link.pk]))
        self.assertFalse(ChannelCategory.objects.filter(pk=link.pk).exists())

    def test_unknown_channel_is_reported(self):
        response = self.client.post(
            reverse("categories:exclude"),
            {"channel_id": "nope", "category": self.category.pk},
            follow=True,
        )
        self.assertContains(response, "پیدا نشد")
