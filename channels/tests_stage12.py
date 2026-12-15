"""Stage A regression tests: filter semantics, FTS substring search, warnings."""

from __future__ import annotations

from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.urls import reverse

from categories.models import Category, ChannelCategory
from core.text import normalize_fa

from .filters import parse_filters, run_query
from .fts import fts5_available, fts_enabled, trigram_supported
from .models import Channel, Post
from .tests_stage6 import Stage6Base


class CategoryLogicTests(Stage6Base):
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

    def test_main_only_works_without_selected_categories(self):
        ids, _ = self.query_ids(cat_main="1")
        self.assertEqual(ids, {"ch1", "ch2", "ch3"})

        ids, _ = self.query_ids(cat_main="1", level="strong")
        self.assertEqual(ids, {"ch1", "ch3"})

        # An excluded link must never satisfy "main category".
        self.link(self.ch4, self.shop, rank=1, is_excluded=True)
        ids, _ = self.query_ids(cat_main="1")
        self.assertEqual(ids, {"ch1", "ch2", "ch3"})

    def test_exact_counts_extra_links_regardless_of_level(self):
        # ch5 has a third category that is only "probable". It must still
        # disqualify the channel from "exactly these categories".
        ch5 = self.make_channel("ch5")
        self.link(ch5, self.shop, rank=1)
        self.link(ch5, self.news, rank=2)
        self.link(
            ch5,
            self.sport,
            rank=3,
            level=ChannelCategory.Level.PROBABLE,
        )
        # ch6 has exactly the selected set and is strong.
        ch6 = self.make_channel("ch6")
        self.link(ch6, self.shop, rank=1)
        self.link(ch6, self.news, rank=2)
        # ch7 has an extra link, but its second selected link is only probable.
        ch7 = self.make_channel("ch7")
        self.link(ch7, self.shop, rank=1)
        self.link(
            ch7,
            self.news,
            rank=2,
            level=ChannelCategory.Level.PROBABLE,
        )

        no_level, _ = self.query_ids(
            cats=[self.shop.pk, self.news.pk],
            cat_logic="and",
            cat_exact="1",
        )
        strong, _ = self.query_ids(
            cats=[self.shop.pk, self.news.pk],
            cat_logic="and",
            cat_exact="1",
            level="strong",
        )

        self.assertEqual(no_level, {"ch1", "ch6", "ch7"})
        self.assertEqual(strong, {"ch1", "ch6"})
        self.assertNotIn("ch5", no_level)
        self.assertNotIn("ch5", strong)
        # Adding a level filter must never widen the result set.
        self.assertTrue(strong <= no_level)

    def test_exact_forces_and_and_reports_it(self):
        filters = parse_filters(
            {
                "cats": [self.shop.pk, self.news.pk],
                "cat_logic": "or",
                "cat_exact": "1",
            }
        )
        self.assertEqual(filters.category_logic, "and")
        self.assertTrue(
            any("منطق دسته" in warning for warning in filters.warnings)
        )

        ids, _ = self.query_ids(
            cats=[self.shop.pk, self.news.pk],
            cat_logic="or",
            cat_exact="1",
        )
        self.assertEqual(ids, {"ch1"})

    def test_exact_without_categories_warns(self):
        filters = parse_filters({"cat_exact": "1"})
        self.assertTrue(filters.category_exact)
        self.assertTrue(any("دسته" in warning for warning in filters.warnings))

    def test_exact_hides_and_disables_category_logic_ui(self):
        response = self.client.get(
            reverse("channels:list"),
            {"cats": [self.shop.pk], "cat_exact": "1"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-cat-logic-field hidden")
        self.assertContains(response, '<select name="cat_logic" disabled>')
        self.assertContains(response, "data-cat-exact-note")

        response = self.client.get(reverse("channels:list"))
        self.assertNotContains(response, "data-cat-logic-field hidden")

    def test_category_count_and_uncategorized_respect_level(self):
        # ch1 has two strong links; ch2 only a probable one; ch3 one strong.
        ids, _ = self.query_ids(cat_min="2", level="strong")
        self.assertEqual(ids, {"ch1"})

        ids, _ = self.query_ids(cat_max="1", level="strong")
        self.assertEqual(ids, {"ch2", "ch3", "ch4"})

        # With level=strong, a channel whose only link is probable counts as
        # uncategorized, exactly like the category count does.
        ids, _ = self.query_ids(uncategorized="1", level="strong")
        self.assertEqual(ids, {"ch2", "ch4"})


class FilterWarningTests(Stage6Base):
    def setUp(self):
        super().setUp()
        self.ch1 = self.make_channel(
            "ch1", members=100, view_percent=50
        )
        self.ch2 = self.make_channel("ch2", members=200)
        self.link(self.ch1, self.shop, rank=1)

    def test_non_numeric_members_are_ignored_with_warning(self):
        filters = parse_filters({"mmin": "abc"})
        self.assertIsNone(filters.members_min)
        self.assertTrue(any("اعضا" in warning for warning in filters.warnings))
        result = run_query(filters)
        self.assertEqual(result.total, 2)
        self.assertTrue(result.warnings)

    def test_negative_members_and_view_are_ignored_with_warning(self):
        filters = parse_filters({"mmin": "-5", "vmin": "-2"})
        self.assertIsNone(filters.members_min)
        self.assertIsNone(filters.view_min)
        self.assertTrue(any("اعضا" in warning for warning in filters.warnings))
        self.assertTrue(any("بازدید" in warning for warning in filters.warnings))

    def test_reversed_ranges_warn(self):
        filters = parse_filters(
            {"vmin": "90", "vmax": "10", "mmin": "500", "mmax": "100"}
        )
        self.assertTrue(any("معکوس" in warning for warning in filters.warnings))
        result = run_query(filters)
        self.assertTrue(any("معکوس" in warning for warning in result.warnings))

    def test_vnull_only_with_range_warns_and_ignores_range(self):
        filters = parse_filters({"vnull": "only", "vmin": "10", "vmax": "20"})
        self.assertIsNone(filters.view_min)
        self.assertIsNone(filters.view_max)
        self.assertTrue(
            any("فقط بدون" in warning for warning in filters.warnings)
        )

    def test_uncategorized_with_selected_categories_warns(self):
        filters = parse_filters(
            {"uncategorized": "1", "cats": [self.shop.pk]}
        )
        self.assertTrue(
            any("بدون دسته" in warning for warning in filters.warnings)
        )
        result = run_query(filters)
        self.assertEqual({row["channel_id"] for row in result.rows}, {"ch2"})

    def test_category_count_invalid_values_warn(self):
        filters = parse_filters({"cat_min": "x", "cat_max": "-1"})
        self.assertIsNone(filters.category_min)
        self.assertIsNone(filters.category_max)
        self.assertTrue(any("دسته" in warning for warning in filters.warnings))

    def test_json_endpoint_returns_warnings(self):
        response = self.client.get(
            reverse("channels:data"), {"mmin": "abc"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["warnings"])

    def test_html_page_renders_warnings(self):
        response = self.client.get(
            reverse("channels:list"), {"mmin": "abc"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "باید عدد باشد")


class FtsTrigramTests(TestCase):
    def setUp(self):
        self.channel = Channel.objects.create(
            channel_id="fts_shop",
            name="فروشگاه نمونه",
            name_norm=normalize_fa("فروشگاه نمونه"),
        )
        self.post = Post.objects.create(
            channel=self.channel,
            post_id="1",
            text="فروشگاه لباس زنانه",
            text_norm=normalize_fa("فروشگاه لباس زنانه"),
            kind=Post.Kind.LATEST,
        )

    def test_fts_tokenizer_is_trigram(self):
        if not fts5_available():
            self.skipTest("FTS5 در این نسخه SQLite موجود نیست")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' "
                "AND name='channels_post_fts'"
            )
            row = cursor.fetchone()
        self.assertIsNotNone(row)
        self.assertIn("trigram", (row[0] or "").lower())

    def test_post_substring_matches_like_name_and_bio(self):
        if not fts_enabled():
            self.skipTest("FTS5 در این نسخه SQLite موجود نیست")
        # "فروش" is a prefix/substring of the post token "فروشگاه"; name and
        # bio search already match it with icontains.
        for scope in ("posts", "name"):
            result = run_query(
                parse_filters({"q": "فروش", "scope": [scope], "mode": "all"})
            )
            self.assertEqual(
                {row["channel_id"] for row in result.rows},
                {"fts_shop"},
                scope,
            )

    def test_short_terms_fall_back_to_like(self):
        if not fts_enabled():
            self.skipTest("FTS5 در این نسخه SQLite موجود نیست")
        result = run_query(
            parse_filters({"q": "فر", "scope": ["posts"], "mode": "all"})
        )
        self.assertEqual(
            {row["channel_id"] for row in result.rows}, {"fts_shop"}
        )

    def test_trigram_is_probed_on_supported_sqlite(self):
        if not fts5_available():
            self.skipTest("FTS5 در این نسخه SQLite موجود نیست")
        if connection.get_database_version() < (3, 34, 0):
            self.skipTest("SQLite قدیمی‌تر از 3.34 است")
        self.assertTrue(trigram_supported(connection))

    def test_old_sqlite_falls_back_to_like_with_persian_warning(self):
        with (
            patch("channels.fts.fts5_available", return_value=True),
            patch("channels.fts.trigram_available", return_value=False),
            patch("channels.fts.sqlite_version_info", return_value=(3, 33, 0)),
        ):
            self.assertFalse(fts_enabled())
            result = run_query(
                parse_filters(
                    {"q": "فروش", "scope": ["posts"], "mode": "all"}
                )
            )
        self.assertEqual(
            {row["channel_id"] for row in result.rows}, {"fts_shop"}
        )
        self.assertTrue(
            any(
                "SQLite" in warning
                and "trigram" in warning
                and "LIKE" in warning
                for warning in result.warnings
            )
        )
