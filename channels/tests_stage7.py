"""Stage 7 tests: channel detail page and manual category editing."""

from __future__ import annotations

from datetime import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from categories.engine import categorize_channels
from categories.manual import recompute_channel_shop
from categories.models import CategorizationSettings, Category, ChannelCategory, Keyword
from core.text import normalize_fa

from .filters import parse_filters, run_query
from .models import Channel, Post


class Stage7Base(TestCase):
    def setUp(self):
        self.settings = CategorizationSettings.load()
        self.settings.min_score = 1
        self.settings.posts_only_min_score = 0
        self.settings.relative_cutoff = 0
        self.settings.max_categories = 0
        self.settings.save()

        self.shop = Category.objects.create(
            name="فروشگاهی/تجاری", group="تجاری و فروش", color="#112233", is_commercial=True
        )
        self.news = Category.objects.create(name="خبری", color="#445566")
        self.sport = Category.objects.create(name="ورزشی", color="#778899")

    def make_channel(
        self,
        channel_id,
        *,
        name="",
        bio="",
        members=None,
        view_percent=None,
        avg_views_old=None,
        status="",
        is_shop=False,
        extracted_at=None,
        result_type="",
        note="",
    ):
        return Channel.objects.create(
            channel_id=channel_id,
            name=name,
            name_norm=normalize_fa(name),
            bio=bio,
            bio_norm=normalize_fa(bio),
            members=members,
            view_percent=view_percent,
            avg_views_old=avg_views_old,
            status=status,
            is_shop=is_shop,
            extracted_at=extracted_at,
            result_type=result_type,
            note=note,
        )

    def link(
        self,
        channel,
        category,
        *,
        rank=1,
        score=6,
        source_type=ChannelCategory.SourceType.AUTO,
        level=ChannelCategory.Level.STRONG,
        is_excluded=False,
        matched_keywords=None,
    ):
        return ChannelCategory.objects.create(
            channel=channel,
            category=category,
            score=score,
            source=ChannelCategory.Source.NAME,
            source_type=source_type,
            matched_keywords=matched_keywords or [],
            rank=rank,
            level=level,
            is_excluded=is_excluded,
        )

    def make_post(
        self,
        channel,
        post_id,
        text,
        kind=Post.Kind.LATEST,
        views=0,
        is_forwarded=False,
        published_at=None,
    ):
        return Post.objects.create(
            channel=channel,
            post_id=post_id,
            text=text,
            text_norm=normalize_fa(text),
            kind=kind,
            views=views,
            is_forwarded=is_forwarded,
            published_at=published_at,
        )

    def detail_url(self, channel, query=""):
        url = reverse("channels:detail", args=[channel.channel_id])
        return url + (("?" + query) if query else "")

    def post_json(self, url, data=None):
        return self.client.post(
            url,
            data or {},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )


class DetailRenderTests(Stage7Base):
    def test_renders_metadata_bio_posts_and_categories(self):
        channel = self.make_channel(
            "ch1",
            name="فروشگاه نمونه",
            bio="خط اول\nخط دوم",
            members=1000,
            view_percent=42.5,
            avg_views_old=300,
            status=Channel.Status.COMPLETE,
            is_shop=True,
            extracted_at=timezone.make_aware(datetime(2026, 1, 2, 3, 4)),
            result_type="ok",
            note="یادداشت مدیر",
        )
        self.link(
            channel,
            self.shop,
            rank=1,
            score=8,
            matched_keywords=["فروشگاه", "مزون"],
        )
        self.make_post(
            channel, "p1", "پست مشترک", kind=Post.Kind.LATEST, views=300,
            published_at=timezone.make_aware(datetime(2026, 1, 1, 10, 0)),
        )
        self.make_post(channel, "p2", "پست فورواردی", kind=Post.Kind.LATEST, views=100, is_forwarded=True)
        self.make_post(channel, "p1", "پست مشترک", kind=Post.Kind.OLDER, views=300)
        self.make_post(channel, "p3", "پست قدیمی", kind=Post.Kind.OLDER, views=50)

        response = self.client.get(self.detail_url(channel))

        self.assertEqual(response.status_code, 200)
        for text in [
            "فروشگاه نمونه",
            "ch1",
            "کپی",
            "۱٬۰۰۰",
            "۴۲٫۵٪",
            "۳۰۰",
            "فروشگاهی",
            "یادداشت مدیر",
            "۱۴۰۴/۱۰/۱۲ ۰۳:۰۴",
            "ok",
        ]:
            self.assertContains(response, text)
        self.assertContains(response, "خط اول<br>خط دوم")
        self.assertContains(response, "پست مشترک")
        self.assertContains(response, "پست فورواردی")
        self.assertContains(response, "پست قدیمی")
        self.assertContains(response, "فورواردی")
        self.assertContains(response, "در هر دو")
        self.assertContains(response, "نسبت به اعضا: ۳۰٪")
        self.assertContains(response, "فروشگاهی/تجاری")
        self.assertContains(response, "قوی")
        self.assertContains(response, "خودکار")
        self.assertContains(response, "فروشگاه")
        self.assertContains(response, "مزون")

    def test_channel_without_posts_categories_or_view_percent(self):
        channel = self.make_channel(
            "empty", name="خالی", status=Channel.Status.LOW_ACTIVITY
        )

        response = self.client.get(self.detail_url(channel))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "کم‌فعال")
        # Empty sections are hidden instead of showing placeholders.
        self.assertNotContains(response, "بیوی خام")
        self.assertNotContains(response, 'id="detail-posts"')
        self.assertNotContains(response, "درصد بازدید")
        self.assertContains(response, "این کانال هنوز دسته‌ای ندارد.")

    def test_previous_next_and_back_keep_the_list_query(self):
        first = self.make_channel("c1", name="اول", status=Channel.Status.COMPLETE)
        middle = self.make_channel("c2", name="دوم", status=Channel.Status.COMPLETE)
        last = self.make_channel("c3", name="سوم", status=Channel.Status.COMPLETE)
        query = "status=complete&sort=channel_id&dir=asc&page=1&per_page=50"

        response = self.client.get(self.detail_url(middle, query))

        self.assertEqual(response.context["previous_channel"].pk, first.pk)
        self.assertEqual(response.context["next_channel"].pk, last.pk)
        self.assertContains(response, "بازگشت به لیست")
        self.assertContains(response, "status=complete")
        self.assertEqual(
            response.context["back_url"],
            reverse("channels:list") + "?" + query,
        )

        first_response = self.client.get(self.detail_url(first, query))
        self.assertIsNone(first_response.context["previous_channel"])
        last_response = self.client.get(self.detail_url(last, query))
        self.assertIsNone(last_response.context["next_channel"])

    def test_previous_next_respect_the_current_page_only(self):
        for index in range(1, 4):
            self.make_channel(f"p{index}", name=f"کانال {index}", status=Channel.Status.COMPLETE)

        response = self.client.get(
            self.detail_url(
                Channel.objects.get(channel_id="p3"),
                "status=complete&sort=channel_id&dir=asc&page=2&per_page=2",
            )
        )

        self.assertIsNone(response.context["previous_channel"])
        self.assertIsNone(response.context["next_channel"])


class ManualCategoryTests(Stage7Base):
    def test_add_manual_category_sets_rank_and_shop(self):
        channel = self.make_channel("add1", name="کانال")

        response = self.post_json(
            reverse("channels:category_add", args=[channel.channel_id]),
            {"category_id": self.shop.pk},
        )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["is_shop"])
        self.assertIn("دسته به‌صورت دستی اضافه شد", data["message"])
        self.assertIn("فروشگاهی/تجاری", data["html"])

        link = ChannelCategory.objects.get(channel=channel, category=self.shop)
        self.assertEqual(link.source_type, ChannelCategory.SourceType.MANUAL)
        self.assertEqual(link.rank, 1)
        self.assertEqual(link.level, ChannelCategory.Level.STRONG)
        channel.refresh_from_db()
        self.assertTrue(channel.is_shop)

    def test_add_duplicate_and_restore_excluded(self):
        channel = self.make_channel("add2")
        self.link(
            channel,
            self.news,
            source_type=ChannelCategory.SourceType.MANUAL,
            is_excluded=True,
            rank=0,
        )
        url = reverse("channels:category_add", args=[channel.channel_id])

        response = self.post_json(url, {"category_id": self.news.pk})
        self.assertEqual(response.status_code, 200)
        link = ChannelCategory.objects.get(channel=channel, category=self.news)
        self.assertFalse(link.is_excluded)
        self.assertEqual(link.source_type, ChannelCategory.SourceType.MANUAL)

        duplicate = self.post_json(url, {"category_id": self.news.pk})
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn("قبلاً", duplicate.json()["message"])

    def test_remove_manual_category_deletes_the_row(self):
        channel = self.make_channel("del1")
        link = self.link(
            channel, self.news, source_type=ChannelCategory.SourceType.MANUAL
        )

        response = self.post_json(
            reverse("channels:category_remove", args=[channel.channel_id, link.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("دسته دستی حذف شد", response.json()["message"])
        self.assertFalse(ChannelCategory.objects.filter(pk=link.pk).exists())

    def test_remove_auto_category_keeps_an_excluded_record(self):
        channel = self.make_channel("del2", name="خبر")
        link = self.link(channel, self.news, score=6)
        Keyword.objects.create(
            category=self.news,
            phrase="خبر",
            score_name=6,
            score_bio=4,
            score_posts=2,
            match_mode=Keyword.MatchMode.PREFIX,
        )

        response = self.post_json(
            reverse("channels:category_remove", args=[channel.channel_id, link.pk])
        )

        self.assertEqual(response.status_code, 200)
        link.refresh_from_db()
        self.assertTrue(link.is_excluded)
        self.assertEqual(link.source_type, ChannelCategory.SourceType.MANUAL)
        self.assertEqual(link.rank, 0)

        categorize_channels()

        self.assertTrue(ChannelCategory.objects.filter(pk=link.pk).exists())
        self.assertFalse(
            ChannelCategory.objects.filter(
                channel=channel, category=self.news, source_type="auto"
            ).exists()
        )

    def test_restore_excluded_category(self):
        channel = self.make_channel("restore1")
        link = self.link(
            channel,
            self.news,
            source_type=ChannelCategory.SourceType.MANUAL,
            is_excluded=True,
            rank=0,
        )

        response = self.post_json(
            reverse("channels:category_restore", args=[channel.channel_id, link.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("بازگردانی", response.json()["message"])
        link.refresh_from_db()
        self.assertFalse(link.is_excluded)
        self.assertEqual(link.source_type, ChannelCategory.SourceType.MANUAL)
        self.assertEqual(link.rank, 1)

    def test_set_primary_reorders_manual_then_auto(self):
        channel = self.make_channel("primary1")
        shop_link = self.link(channel, self.shop, rank=1, score=9)
        news_link = self.link(channel, self.news, rank=2, score=7)
        sport_link = self.link(
            channel,
            self.sport,
            rank=0,
            score=0,
            source_type=ChannelCategory.SourceType.MANUAL,
        )

        response = self.post_json(
            reverse("channels:category_primary", args=[channel.channel_id, news_link.pk])
        )

        self.assertEqual(response.status_code, 200)
        news_link.refresh_from_db()
        shop_link.refresh_from_db()
        sport_link.refresh_from_db()
        self.assertEqual(news_link.source_type, ChannelCategory.SourceType.MANUAL)
        self.assertEqual(news_link.rank, 1)
        self.assertEqual(sport_link.rank, 2)
        self.assertEqual(shop_link.rank, 3)

        response = self.post_json(
            reverse("channels:category_primary", args=[channel.channel_id, shop_link.pk])
        )
        self.assertEqual(response.status_code, 200)
        news_link.refresh_from_db()
        shop_link.refresh_from_db()
        sport_link.refresh_from_db()
        self.assertEqual(shop_link.source_type, ChannelCategory.SourceType.MANUAL)
        self.assertEqual(shop_link.rank, 1)
        self.assertEqual(news_link.rank, 2)
        self.assertEqual(sport_link.rank, 3)

    def test_shop_flag_rule_after_manual_change(self):
        channel = self.make_channel("shop1")
        manual = self.link(
            channel,
            self.shop,
            score=0,
            source_type=ChannelCategory.SourceType.MANUAL,
        )
        self.assertTrue(recompute_channel_shop(channel))
        channel.refresh_from_db()
        self.assertTrue(channel.is_shop)

        manual.is_excluded = True
        manual.save(update_fields=["is_excluded"])
        self.assertFalse(recompute_channel_shop(channel))
        channel.refresh_from_db()
        self.assertFalse(channel.is_shop)

        shop2 = Category.objects.create(name="فروش دوم", is_commercial=True)
        auto_high = self.link(channel, shop2, score=6)
        self.assertTrue(recompute_channel_shop(channel))

        auto_high.score = 5
        auto_high.save(update_fields=["score"])
        self.assertFalse(recompute_channel_shop(channel))

    def test_non_ajax_post_redirects_to_detail_with_query(self):
        channel = self.make_channel("redirect1")
        response = self.client.post(
            reverse("channels:category_add", args=[channel.channel_id]),
            {"category_id": self.news.pk},
            QUERY_STRING="status=complete",
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(channel.channel_id, response["Location"])
        self.assertIn("status=complete", response["Location"])

    def test_list_badges_reflect_manual_changes(self):
        channel = self.make_channel("list1", name="کانال", status=Channel.Status.COMPLETE)
        self.link(channel, self.news, rank=1, score=6)

        list_response = self.client.get(
            reverse("channels:list"), {"status": "complete"}
        )
        self.assertContains(
            list_response,
            reverse("channels:detail", args=[channel.channel_id])
            + "?status=complete",
        )

        self.post_json(
            reverse("channels:category_add", args=[channel.channel_id]),
            {"category_id": self.shop.pk},
        )

        result = run_query(parse_filters({"status": "complete"}))
        row = next(item for item in result.rows if item["channel_id"] == channel.channel_id)
        self.assertTrue(row["is_shop"])
        names = {item["name"] for item in row["categories"]}
        self.assertEqual(names, {"خبری", "فروشگاهی/تجاری"})
        main = next(item for item in row["categories"] if item["is_main"])
        self.assertEqual(main["name"], "فروشگاهی/تجاری")


class RecategorizationProtectionTests(Stage7Base):
    def test_full_categorization_keeps_manual_and_excluded_rows(self):
        channel = self.make_channel("protect", name="خبر ورزش")
        manual = self.link(
            channel,
            self.sport,
            score=0,
            rank=1,
            source_type=ChannelCategory.SourceType.MANUAL,
            matched_keywords=["ورزش"],
        )
        excluded = self.link(
            channel,
            self.shop,
            score=0,
            rank=0,
            source_type=ChannelCategory.SourceType.MANUAL,
            is_excluded=True,
        )
        Keyword.objects.create(
            category=self.news,
            phrase="خبر",
            score_name=6,
            score_bio=0,
            score_posts=0,
            match_mode=Keyword.MatchMode.PREFIX,
        )

        categorize_channels()

        manual.refresh_from_db()
        excluded.refresh_from_db()
        self.assertEqual(manual.source_type, ChannelCategory.SourceType.MANUAL)
        self.assertEqual(manual.matched_keywords, ["ورزش"])
        self.assertFalse(manual.is_excluded)
        self.assertTrue(excluded.is_excluded)
        self.assertEqual(excluded.source_type, ChannelCategory.SourceType.MANUAL)
        self.assertTrue(
            ChannelCategory.objects.filter(
                channel=channel, category=self.news, source_type="auto"
            ).exists()
        )
        self.assertFalse(
            ChannelCategory.objects.filter(
                channel=channel, category=self.shop, source_type="auto"
            ).exists()
        )
