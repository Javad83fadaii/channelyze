"""Stage 6 tests: database filters, search, pagination, exports and saved filters."""

from __future__ import annotations

import csv
import io
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from categories.models import Category, ChannelCategory
from core.text import normalize_fa

from .filters import parse_filters, run_query
from .models import Channel, Post, SavedFilter


class Stage6Base(TestCase):
    def setUp(self):
        self.shop = Category.objects.create(
            name="فروشگاهی/تجاری", color="#112233", is_commercial=True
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
        status="",
        is_shop=False,
        avg_views_old=None,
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
        )

    def link(
        self,
        channel,
        category,
        *,
        rank=1,
        level=ChannelCategory.Level.STRONG,
        score=6,
        is_excluded=False,
    ):
        return ChannelCategory.objects.create(
            channel=channel,
            category=category,
            score=score,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.AUTO,
            matched_keywords=[],
            rank=rank,
            level=level,
            is_excluded=is_excluded,
        )

    def make_post(self, channel, post_id, text, kind=Post.Kind.LATEST):
        return Post.objects.create(
            channel=channel,
            post_id=post_id,
            text=text,
            text_norm=normalize_fa(text),
            kind=kind,
        )

    def query_ids(self, **params):
        params.setdefault("per_page", 200)
        result = run_query(parse_filters(params))
        return {row["channel_id"] for row in result.rows}, result

    def row_by_id(self, result, channel_id):
        return next(row for row in result.rows if row["channel_id"] == channel_id)


class ViewFilterTests(Stage6Base):
    def setUp(self):
        super().setUp()
        self.high = self.make_channel("high", view_percent=150)
        self.mid = self.make_channel("mid", view_percent=50)
        self.null_low = self.make_channel(
            "null_low", status=Channel.Status.LOW_ACTIVITY
        )
        self.null_data = self.make_channel(
            "null_data", status=Channel.Status.NO_DATA
        )
        self.null_old = self.make_channel(
            "null_old", status=Channel.Status.COMPLETE, avg_views_old=None
        )
        self.null_missing = self.make_channel(
            "null_missing", status=Channel.Status.NOT_FOUND
        )

    def test_range_has_no_100_cap_and_auto_excludes_null(self):
        ids, _ = self.query_ids(vmin=100)
        self.assertEqual(ids, {"high"})
        ids, _ = self.query_ids(vmin=0, vmax=100)
        self.assertEqual(ids, {"mid"})

    def test_null_include_mode(self):
        ids, _ = self.query_ids(vmin=10, vnull="include")
        self.assertEqual(ids, {"high", "mid", "null_low", "null_data", "null_old", "null_missing"})

    def test_null_only_mode_and_reasons(self):
        ids, result = self.query_ids(vnull="only")
        self.assertEqual(ids, {"null_low", "null_data", "null_old", "null_missing"})
        self.assertEqual(
            self.row_by_id(result, "null_low")["view_reason"], "کم‌فعال"
        )
        self.assertEqual(
            self.row_by_id(result, "null_data")["view_reason"], "بدون داده"
        )
        self.assertEqual(
            self.row_by_id(result, "null_old")["view_reason"],
            "کمتر از ۳ پست قدیمی",
        )
        self.assertEqual(
            self.row_by_id(result, "null_missing")["view_reason"], "موجود نیست"
        )

    def test_null_exclude_mode_even_without_range(self):
        ids, _ = self.query_ids(vnull="exclude")
        self.assertEqual(ids, {"high", "mid"})


class MemberStatusTests(Stage6Base):
    def setUp(self):
        super().setUp()
        self.a = self.make_channel(
            "a", members=100, status=Channel.Status.COMPLETE
        )
        self.b = self.make_channel(
            "b", members=1000, status=Channel.Status.LOW_ACTIVITY
        )
        self.c = self.make_channel("c", members=5000, status=Channel.Status.COMPLETE)

    def test_member_range(self):
        ids, _ = self.query_ids(mmin=500)
        self.assertEqual(ids, {"b", "c"})
        ids, _ = self.query_ids(mmin=500, mmax=1000)
        self.assertEqual(ids, {"b"})

    def test_multi_status(self):
        ids, _ = self.query_ids(status=["complete"])
        self.assertEqual(ids, {"a", "c"})
        ids, _ = self.query_ids(
            status=["complete", "low_activity"]
        )
        self.assertEqual(ids, {"a", "b", "c"})


class CategoryFilterTests(Stage6Base):
    def setUp(self):
        super().setUp()
        self.ch1 = self.make_channel("ch1")
        self.ch2 = self.make_channel("ch2")
        self.ch3 = self.make_channel("ch3")
        self.ch4 = self.make_channel("ch4")
        self.link(self.ch1, self.shop, rank=1)
        self.link(self.ch1, self.news, rank=2)
        self.link(self.ch2, self.news, rank=1, level=ChannelCategory.Level.PROBABLE)
        self.link(self.ch3, self.sport, rank=1)

    def test_and_or_exclude(self):
        ids, _ = self.query_ids(
            cats=[self.shop.pk, self.news.pk], cat_logic="and"
        )
        self.assertEqual(ids, {"ch1"})
        ids, _ = self.query_ids(
            cats=[self.shop.pk, self.news.pk], cat_logic="or"
        )
        self.assertEqual(ids, {"ch1", "ch2"})
        ids, _ = self.query_ids(
            cats=[self.shop.pk, self.news.pk], cat_logic="exclude"
        )
        self.assertEqual(ids, {"ch3", "ch4"})

    def test_exact_category_set_excludes_extra_categories(self):
        self.link(self.ch4, self.shop, rank=1)
        self.link(self.ch4, self.news, rank=2)
        self.link(self.ch4, self.sport, rank=3)

        # Without the exact toggle, extra categories are allowed.
        ids, _ = self.query_ids(
            cats=[self.shop.pk, self.news.pk], cat_logic="and"
        )
        self.assertEqual(ids, {"ch1", "ch4"})

        # With it, the selected set must be the channel's whole category set.
        ids, _ = self.query_ids(
            cats=[self.shop.pk, self.news.pk],
            cat_logic="and",
            cat_exact="1",
        )
        self.assertEqual(ids, {"ch1"})
        ids, _ = self.query_ids(cats=[self.news.pk], cat_exact="1")
        self.assertEqual(ids, {"ch2"})

        self.assertTrue(
            parse_filters(
                {"cats": [self.news.pk], "cat_exact": "1"}
            ).category_exact
        )

    def test_main_category_only(self):
        ids, _ = self.query_ids(cats=[self.news.pk], cat_main="1")
        self.assertEqual(ids, {"ch2"})
        ids, _ = self.query_ids(cats=[self.shop.pk], cat_main="1")
        self.assertEqual(ids, {"ch1"})

    def test_level_filter(self):
        ids, _ = self.query_ids(cats=[self.news.pk], level="strong")
        self.assertEqual(ids, {"ch1"})
        ids, _ = self.query_ids(cats=[self.news.pk], level="probable")
        self.assertEqual(ids, {"ch2"})
        ids, _ = self.query_ids(level="probable")
        self.assertEqual(ids, {"ch2"})

    def test_category_count_and_uncategorized(self):
        ids, _ = self.query_ids(cat_min=2)
        self.assertEqual(ids, {"ch1"})
        ids, _ = self.query_ids(cat_max=1)
        self.assertEqual(ids, {"ch2", "ch3", "ch4"})
        ids, _ = self.query_ids(uncategorized="1")
        self.assertEqual(ids, {"ch4"})

    def test_excluded_links_are_ignored_everywhere(self):
        self.ch3.channel_categories.all().delete()
        self.link(self.ch3, self.news, is_excluded=True)
        ids, _ = self.query_ids(cats=[self.news.pk])
        self.assertEqual(ids, {"ch1", "ch2"})
        ids, _ = self.query_ids(uncategorized="1")
        self.assertEqual(ids, {"ch3", "ch4"})
        ids, _ = self.query_ids(cat_min=1)
        self.assertEqual(ids, {"ch1", "ch2"})

    def test_shop_filter(self):
        self.ch1.is_shop = True
        self.ch1.save(update_fields=["is_shop"])
        ids, _ = self.query_ids(shop="yes")
        self.assertEqual(ids, {"ch1"})
        ids, _ = self.query_ids(shop="no")
        self.assertEqual(ids, {"ch2", "ch3", "ch4"})

    def test_combined_filters(self):
        self.ch1.members = 1200
        self.ch1.view_percent = 55
        self.ch1.status = Channel.Status.COMPLETE
        self.ch1.is_shop = True
        self.ch1.save()
        self.ch2.members = 10
        self.ch2.view_percent = 5
        self.ch2.status = Channel.Status.LOW_ACTIVITY
        self.ch2.save()
        ids, _ = self.query_ids(
            mmin=500,
            vmin=10,
            status=["complete"],
            cats=[self.shop.pk, self.news.pk],
            cat_logic="or",
            level="strong",
            shop="yes",
        )
        self.assertEqual(ids, {"ch1"})


class SearchTests(Stage6Base):
    def setUp(self):
        super().setUp()
        self.name_match = self.make_channel(
            "name_match", name="آموزش خیاطی", bio="توضیح"
        )
        self.bio_match = self.make_channel(
            "bio_match", name="کانال دیگر", bio="فروش لباس زنانه"
        )
        self.post_match = self.make_channel("post_match", name="سوم")
        self.make_post(self.post_match, "1", "کلاس آموزش آنلاین")
        self.make_post(self.post_match, "2", "کیف چرمی")
        self.other = self.make_channel("other", name="بی‌ربط", bio="هیچ چیز")

    def test_three_scopes(self):
        ids, _ = self.query_ids(q="آموزش", scope=["name"], mode="all")
        self.assertEqual(ids, {"name_match"})
        ids, _ = self.query_ids(q="لباس", scope=["bio"], mode="all")
        self.assertEqual(ids, {"bio_match"})
        ids, _ = self.query_ids(q="آموزش", scope=["posts"], mode="all")
        self.assertEqual(ids, {"post_match"})
        ids, _ = self.query_ids(
            q="آموزش", scope=["name", "bio", "posts"], mode="all"
        )
        self.assertEqual(ids, {"name_match", "post_match"})

    def test_three_modes(self):
        ids, _ = self.query_ids(
            q="آموزش خیاطی", scope=["name"], mode="all"
        )
        self.assertEqual(ids, {"name_match"})
        ids, _ = self.query_ids(
            q="لباس کیف", scope=["bio"], mode="any"
        )
        self.assertEqual(ids, {"bio_match"})
        ids, _ = self.query_ids(
            q="آموزش خیاطی", scope=["name"], mode="phrase"
        )
        self.assertEqual(ids, {"name_match"})
        ids, _ = self.query_ids(
            q="خیاطی آموزش", scope=["name"], mode="phrase"
        )
        self.assertEqual(ids, set())

    def test_search_is_normalized(self):
        ids, _ = self.query_ids(q="آموزش", scope=["name"], mode="all")
        self.assertEqual(ids, {"name_match"})
        # Arabic kaf/yeh must behave like the Persian letters in stored text.
        self.make_channel("arabic", name="كلاس جديد")
        ids, _ = self.query_ids(q="کلاس", scope=["name"], mode="all")
        self.assertEqual(ids, {"arabic"})

    def test_like_fallback_for_posts(self):
        with patch("channels.filters.fts_enabled", return_value=False):
            ids, _ = self.query_ids(q="آموزش", scope=["posts"], mode="all")
        self.assertEqual(ids, {"post_match"})

    def test_duplicate_latest_and_older_posts_do_not_duplicate_channel(self):
        self.make_post(
            self.post_match, "1", "کلاس آموزش آنلاین", kind=Post.Kind.OLDER
        )
        with patch("channels.filters.fts_enabled", return_value=False):
            ids, result = self.query_ids(q="آموزش", scope=["posts"], mode="all")
        self.assertEqual(ids, {"post_match"})
        self.assertEqual(result.total, 1)


class PaginationSortTests(Stage6Base):
    def setUp(self):
        super().setUp()
        self.a = self.make_channel("a", name="پ", members=300)
        self.b = self.make_channel("b", name="ب", members=100)
        self.c = self.make_channel("c", name="الف", members=200)

    def test_members_sort_and_server_pagination(self):
        for index in range(51):
            self.make_channel(f"extra{index}", members=index)
        result = run_query(
            parse_filters({"sort": "members", "dir": "desc", "per_page": "50"})
        )
        self.assertEqual(result.rows[0]["channel_id"], "a")
        self.assertEqual(result.total, 54)
        self.assertEqual(result.pages, 2)
        self.assertEqual(len(result.rows), 50)
        result = run_query(
            parse_filters(
                {"sort": "members", "dir": "desc", "per_page": "50", "page": "2"}
            )
        )
        self.assertEqual(len(result.rows), 4)

    def test_name_sort(self):
        result = run_query(parse_filters({"sort": "name", "dir": "asc"}))
        self.assertEqual([row["channel_id"] for row in result.rows], ["c", "b", "a"])

    def test_view_percent_sort_and_per_page_choices(self):
        self.a.view_percent = 20
        self.a.save(update_fields=["view_percent"])
        self.b.view_percent = 80
        self.b.save(update_fields=["view_percent"])
        self.c.view_percent = 50
        self.c.save(update_fields=["view_percent"])
        result = run_query(parse_filters({"sort": "view_percent", "dir": "desc"}))
        self.assertEqual([row["channel_id"] for row in result.rows], ["b", "c", "a"])
        result = run_query(
            parse_filters({"sort": "view_percent", "dir": "asc", "per_page": "100"})
        )
        self.assertEqual(result.per_page, 100)
        self.assertEqual([row["channel_id"] for row in result.rows], ["a", "c", "b"])
        # Unknown page sizes fall back to 50; an empty result still has one page.
        self.assertEqual(parse_filters({"per_page": "999"}).per_page, 50)
        empty = run_query(parse_filters({"q": "یافت‌نمی‌شود"}))
        self.assertEqual(empty.total, 0)
        self.assertEqual(empty.pages, 1)


class EndpointTests(Stage6Base):
    def setUp(self):
        super().setUp()
        self.ch1 = self.make_channel(
            "ch1",
            name="فروشگاه نمونه",
            bio="فروش لباس",
            members=1200,
            view_percent=42.5,
            status="complete",
            is_shop=True,
        )
        self.ch2 = self.make_channel("ch2", name="خبری", members=10)
        self.link(self.ch1, self.shop, rank=1)
        self.link(self.ch1, self.news, rank=2, level=ChannelCategory.Level.PROBABLE)
        self.link(self.ch2, self.news, rank=1)
        self.make_post(self.ch2, "9", "خبر فوری")

    def test_html_page_contains_filters_and_results(self):
        response = self.client.get(reverse("channels:list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "فیلترها")
        self.assertContains(response, "ch1")
        self.assertContains(response, "وضعیت (چندانتخابی)")
        self.assertContains(response, "خروجی Excel")
        # Multi-select filters render as toggleable options with "only this".
        self.assertContains(response, "data-multi-group")
        self.assertContains(response, "data-only-this")
        self.assertContains(response, 'name="cats"')
        self.assertContains(response, 'name="cat_exact"')
        self.assertContains(response, "فقط همین دسته‌ها")
        self.assertNotContains(response, '<select name="cats" multiple')

    def test_page_categories_use_one_query(self):
        for index in range(5):
            channel = self.make_channel(f"extra{index}", members=index)
            self.link(channel, self.sport, rank=1)
            self.link(channel, self.news, rank=2)
        with self.assertNumQueries(3):
            result = run_query(parse_filters({"per_page": "50"}))
        self.assertEqual(len(result.rows), 7)

    def test_json_endpoint_shape_and_timing(self):
        response = self.client.get(
            reverse("channels:data"), {"q": "فروش", "scope": "name"}
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["rows"][0]["channel_id"], "ch1")
        self.assertIn("elapsed_ms", data)
        self.assertGreaterEqual(data["elapsed_ms"], 0)
        self.assertEqual(len(data["rows"][0]["categories"]), 2)
        self.assertTrue(data["rows"][0]["categories"][0]["is_main"])

    def test_detail_page(self):
        response = self.client.get(
            reverse("channels:detail", args=[self.ch1.channel_id])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "فروشگاه نمونه")

    def test_export_csv_columns_and_rows(self):
        response = self.client.get(reverse("channels:export", args=["csv"]))
        self.assertEqual(response.status_code, 200)
        body = b"".join(response.streaming_content)
        self.assertTrue(body.startswith(b"\xef\xbb\xbf"))
        rows = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
        self.assertEqual(rows[0], [
            "نام",
            "شناسه",
            "تعداد اعضا",
            "وضعیت",
            "درصد بازدید",
            "is_shop",
            "دسته اصلی",
            "سایر دسته‌ها",
            "نوع دسته",
            "امتیاز دسته اصلی",
        ])
        self.assertEqual(len(rows), 3)
        ch1_row = next(row for row in rows[1:] if row[1] == "ch1")
        self.assertEqual(len(ch1_row), 10)
        self.assertEqual(ch1_row[0], "فروشگاه نمونه")
        self.assertEqual(ch1_row[2], "1200")
        self.assertEqual(ch1_row[4], "42.5")
        self.assertEqual(ch1_row[5], "بله")
        self.assertEqual(ch1_row[6], "فروشگاهی/تجاری")
        self.assertEqual(ch1_row[7], "خبری")
        self.assertEqual(ch1_row[8], "خودکار")
        self.assertEqual(ch1_row[9], "6.0")

    def test_export_uses_current_filter_not_only_page(self):
        response = self.client.get(
            reverse("channels:export", args=["csv"]),
            {"q": "فروش", "scope": "name"},
        )
        body = b"".join(response.streaming_content)
        rows = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
        self.assertEqual([row[1] for row in rows[1:]], ["ch1"])

    def test_export_excel_opens_and_has_columns(self):
        from openpyxl import load_workbook

        response = self.client.get(reverse("channels:export", args=["xlsx"]))
        self.assertEqual(response.status_code, 200)
        body = b"".join(response.streaming_content)
        workbook = load_workbook(io.BytesIO(body), read_only=True)
        worksheet = workbook.active
        rows = list(worksheet.iter_rows(values_only=True))
        self.assertEqual(rows[0][0], "نام")
        self.assertEqual(len(rows[0]), 10)
        self.assertEqual(len(rows), 3)
        ids = {row[1] for row in rows[1:]}
        self.assertEqual(ids, {"ch1", "ch2"})


class SavedFilterTests(Stage6Base):
    def test_save_list_load_and_delete(self):
        response = self.client.post(
            reverse("channels:save_filter"),
            {"name": "بزرگ‌ها", "query": "mmin=1000&sort=members"},
        )
        self.assertEqual(response.status_code, 302)
        saved = SavedFilter.objects.get(name="بزرگ‌ها")
        self.assertEqual(saved.filters["mmin"], "1000")

        response = self.client.get(reverse("channels:list"))
        self.assertContains(response, "بزرگ‌ها")
        self.assertIn("mmin=1000", response.context["saved_filters"][0]["query"])

        response = self.client.post(
            reverse("channels:delete_filter", args=[saved.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(SavedFilter.objects.filter(pk=saved.pk).exists())

    def test_save_requires_name(self):
        response = self.client.post(
            reverse("channels:save_filter"), {"name": "", "query": "mmin=1"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SavedFilter.objects.count(), 0)
