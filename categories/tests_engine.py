"""Tests for the automatic categorization engine (stage 5b)."""

import time
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from channels.models import Channel, Post
from core.text import normalize_fa

from .engine import categorize_channels, preview_categorization, uncategorized_channels
from .models import CategorizationSettings, Category, ChannelCategory, Keyword


def make_channel(channel_id, name="", bio="", posts=None):
    channel = Channel.objects.create(
        channel_id=channel_id,
        name=name,
        name_norm=normalize_fa(name),
        bio=bio,
        bio_norm=normalize_fa(bio),
    )
    for post_id, text, kind in posts or []:
        Post.objects.create(
            channel=channel,
            post_id=post_id,
            text=text,
            text_norm=normalize_fa(text),
            kind=kind,
        )
    return channel


class EngineTestBase(TestCase):
    def setUp(self):
        self.settings = CategorizationSettings.load()
        self.category = Category.objects.create(name="تست")

    def keyword(
        self,
        phrase,
        scores=(6, 4, 2),
        mode=Keyword.MatchMode.CONTAINS,
        category=None,
    ):
        return Keyword.objects.create(
            category=category or self.category,
            phrase=phrase,
            score_name=scores[0],
            score_bio=scores[1],
            score_posts=scores[2],
            weight=int(round(scores[0] / 3)),
            match_mode=mode,
        )


class ExactVsContainsTests(EngineTestBase):
    def test_exact_requires_a_whole_word(self):
        self.keyword("عطر", mode=Keyword.MatchMode.EXACT)
        make_channel("exact_word", name="عطر")
        make_channel("inside_word", name="عطرفروشی")

        report = categorize_channels()

        self.assertEqual(report.links_created, 1)
        self.assertTrue(
            ChannelCategory.objects.filter(channel__channel_id="exact_word").exists()
        )
        self.assertFalse(
            ChannelCategory.objects.filter(channel__channel_id="inside_word").exists()
        )

    def test_contains_matches_inside_a_word(self):
        self.keyword("آموزش", mode=Keyword.MatchMode.CONTAINS)
        make_channel("contains_word", name="آموزشگاه")

        categorize_channels()

        self.assertTrue(
            ChannelCategory.objects.filter(channel__channel_id="contains_word").exists()
        )

    def test_exact_multi_word_phrase_respects_boundaries(self):
        self.keyword("آموزش آنلاین", mode=Keyword.MatchMode.EXACT)
        make_channel("phrase_ok", name="آموزش آنلاین رایگان")
        make_channel("phrase_bad", name="آموزش آنلاینی")

        categorize_channels()

        self.assertTrue(
            ChannelCategory.objects.filter(channel__channel_id="phrase_ok").exists()
        )
        self.assertFalse(
            ChannelCategory.objects.filter(channel__channel_id="phrase_bad").exists()
        )


class PrefixMatchTests(EngineTestBase):
    def test_prefix_matches_word_start_and_last_token_continuation(self):
        self.keyword("رمان", mode=Keyword.MatchMode.PREFIX)
        make_channel("prefix_word", name="رمان")
        make_channel("prefix_continuation", name="رمانی")
        make_channel("prefix_inside", name="آرمان")

        categorize_channels()

        self.assertTrue(
            ChannelCategory.objects.filter(channel__channel_id="prefix_word").exists()
        )
        self.assertTrue(
            ChannelCategory.objects.filter(
                channel__channel_id="prefix_continuation"
            ).exists()
        )
        self.assertFalse(
            ChannelCategory.objects.filter(channel__channel_id="prefix_inside").exists()
        )

    def test_exact_rejects_the_continuation_that_prefix_accepts(self):
        self.keyword("رمان", mode=Keyword.MatchMode.EXACT)
        make_channel("exact_word", name="رمان")
        make_channel("exact_continuation", name="رمانی")

        categorize_channels()

        self.assertTrue(
            ChannelCategory.objects.filter(channel__channel_id="exact_word").exists()
        )
        self.assertFalse(
            ChannelCategory.objects.filter(
                channel__channel_id="exact_continuation"
            ).exists()
        )

    def test_contains_still_matches_inside_a_word_when_selected(self):
        self.keyword("رمان", mode=Keyword.MatchMode.CONTAINS)
        make_channel("contains_inside", name="آرمان")

        categorize_channels()

        self.assertTrue(
            ChannelCategory.objects.filter(
                channel__channel_id="contains_inside"
            ).exists()
        )

    def test_multi_word_prefix_keeps_first_words_complete(self):
        self.keyword("آموزش آنلاین", mode=Keyword.MatchMode.PREFIX)
        make_channel("multi_ok", name="آموزش آنلاین رایگان")
        make_channel("multi_last_token", name="آموزش آنلاینی")
        make_channel("multi_bad", name="آموزش حضوری آنلاین")

        categorize_channels()

        self.assertTrue(
            ChannelCategory.objects.filter(channel__channel_id="multi_ok").exists()
        )
        self.assertTrue(
            ChannelCategory.objects.filter(channel__channel_id="multi_last_token").exists()
        )
        self.assertFalse(
            ChannelCategory.objects.filter(channel__channel_id="multi_bad").exists()
        )


class DoubleCountTests(EngineTestBase):
    def test_overlapping_keywords_keep_only_the_longest_in_one_source(self):
        self.keyword("آموزش", scores=(6, 0, 0), mode=Keyword.MatchMode.PREFIX)
        self.keyword("آموزشگاه", scores=(3, 0, 0), mode=Keyword.MatchMode.PREFIX)
        make_channel("double_education", name="آموزشگاه")

        categorize_channels()

        link = ChannelCategory.objects.get(channel__channel_id="double_education")
        self.assertEqual(link.score, 3)
        self.assertEqual(link.matched_keywords, ["آموزشگاه"])

    def test_overlapping_kala_keywords_keep_only_the_longest(self):
        self.keyword("کالا", scores=(6, 0, 0), mode=Keyword.MatchMode.PREFIX)
        self.keyword("کالای", scores=(4, 0, 0), mode=Keyword.MatchMode.PREFIX)
        make_channel("double_kala", name="کالای")

        categorize_channels()

        link = ChannelCategory.objects.get(channel__channel_id="double_kala")
        self.assertEqual(link.score, 4)
        self.assertEqual(link.matched_keywords, ["کالای"])

    def test_the_same_phrases_count_separately_in_different_sources(self):
        self.keyword("آموزش", scores=(6, 0, 0), mode=Keyword.MatchMode.PREFIX)
        self.keyword("آموزشگاه", scores=(0, 3, 0), mode=Keyword.MatchMode.PREFIX)
        make_channel("two_sources", name="آموزش", bio="آموزشگاه")

        categorize_channels()

        link = ChannelCategory.objects.get(channel__channel_id="two_sources")
        self.assertEqual(link.score, 9)
        self.assertEqual(
            set(link.matched_keywords), {"آموزش", "آموزشگاه"}
        )

    def test_overlapping_posts_count_only_the_longest_per_post(self):
        self.settings.min_score = 1
        self.settings.posts_only_min_score = 0
        self.settings.posts_cap = 0
        self.settings.save()
        self.keyword("آموزش", scores=(0, 0, 2), mode=Keyword.MatchMode.PREFIX)
        self.keyword("آموزشگاه", scores=(0, 0, 5), mode=Keyword.MatchMode.PREFIX)
        make_channel(
            "post_overlap",
            posts=[("1", "آموزشگاه", Post.Kind.LATEST)],
        )

        categorize_channels()

        link = ChannelCategory.objects.get(channel__channel_id="post_overlap")
        self.assertEqual(link.score, 5)
        self.assertEqual(link.matched_keywords, ["آموزشگاه"])


class PostsCapTests(EngineTestBase):
    def _posty(self, posts_cap):
        self.settings.min_score = 1
        self.settings.posts_only_min_score = 0
        self.settings.post_limit = 5
        self.settings.posts_cap = posts_cap
        self.settings.save()
        self.keyword("فروش", scores=(0, 0, 4), mode=Keyword.MatchMode.PREFIX)
        make_channel(
            "capped_posts",
            posts=[
                ("1", "فروش", Post.Kind.LATEST),
                ("2", "فروش", Post.Kind.LATEST),
                ("3", "فروش", Post.Kind.LATEST),
            ],
        )

    def test_posts_cap_limits_total_post_score(self):
        self._posty(6)

        categorize_channels()

        link = ChannelCategory.objects.get(channel__channel_id="capped_posts")
        self.assertEqual(link.score, 6)

    def test_zero_posts_cap_is_unlimited(self):
        self._posty(0)

        categorize_channels()

        link = ChannelCategory.objects.get(channel__channel_id="capped_posts")
        self.assertEqual(link.score, 12)


class PostsOnlyMinScoreTests(EngineTestBase):
    def setUp(self):
        super().setUp()
        self.settings.min_score = 3
        self.settings.posts_only_min_score = 6
        self.settings.post_limit = 5
        self.settings.posts_cap = 0
        self.settings.save()

    def test_posts_only_category_below_threshold_is_dropped(self):
        self.keyword("فروش", scores=(0, 0, 2), mode=Keyword.MatchMode.PREFIX)
        make_channel(
            "posts_four",
            posts=[
                ("1", "فروش", Post.Kind.LATEST),
                ("2", "فروش", Post.Kind.LATEST),
            ],
        )

        categorize_channels()

        self.assertFalse(
            ChannelCategory.objects.filter(channel__channel_id="posts_four").exists()
        )

    def test_posts_only_category_at_threshold_survives(self):
        self.keyword("فروش", scores=(0, 0, 2), mode=Keyword.MatchMode.PREFIX)
        make_channel(
            "posts_six",
            posts=[
                ("1", "فروش", Post.Kind.LATEST),
                ("2", "فروش", Post.Kind.LATEST),
                ("3", "فروش", Post.Kind.LATEST),
            ],
        )

        categorize_channels()

        link = ChannelCategory.objects.get(channel__channel_id="posts_six")
        self.assertEqual(link.score, 6)

    def test_name_signal_uses_the_normal_min_score(self):
        self.keyword("فروش", scores=(2, 0, 2), mode=Keyword.MatchMode.PREFIX)
        make_channel(
            "name_and_post",
            name="فروش",
            posts=[("1", "فروش", Post.Kind.LATEST)],
        )

        categorize_channels()

        link = ChannelCategory.objects.get(channel__channel_id="name_and_post")
        self.assertEqual(link.score, 4)


class LevelTests(EngineTestBase):
    def test_level_is_strong_at_threshold_and_probable_below(self):
        strong = Category.objects.create(name="قوی")
        probable = Category.objects.create(name="محتمل")
        self.keyword("قوی", scores=(6, 0, 0), mode=Keyword.MatchMode.PREFIX, category=strong)
        self.keyword(
            "محتمل", scores=(4, 0, 0), mode=Keyword.MatchMode.PREFIX, category=probable
        )
        make_channel("levels", name="قوی محتمل")

        categorize_channels()

        strong_link = ChannelCategory.objects.get(
            channel__channel_id="levels", category=strong
        )
        probable_link = ChannelCategory.objects.get(
            channel__channel_id="levels", category=probable
        )
        self.assertEqual(strong_link.level, ChannelCategory.Level.STRONG)
        self.assertEqual(probable_link.level, ChannelCategory.Level.PROBABLE)


class IsShopTests(EngineTestBase):
    def setUp(self):
        super().setUp()
        self.settings.min_score = 1
        self.settings.posts_only_min_score = 0
        self.settings.relative_cutoff = 0
        self.settings.max_categories = 0
        self.settings.save()

    def test_commercial_link_at_threshold_marks_shop(self):
        commercial = Category.objects.create(
            name="فروشگاهی/تجاری", is_commercial=True
        )
        self.keyword(
            "فروشگاه", scores=(6, 0, 0), mode=Keyword.MatchMode.PREFIX, category=commercial
        )
        channel = make_channel("shop_true", name="فروشگاه")

        categorize_channels()

        channel.refresh_from_db()
        self.assertTrue(channel.is_shop)

    def test_commercial_link_below_threshold_does_not_mark_shop(self):
        commercial = Category.objects.create(
            name="فروشگاهی/تجاری", is_commercial=True
        )
        self.keyword(
            "فروشگاه", scores=(5, 0, 0), mode=Keyword.MatchMode.PREFIX, category=commercial
        )
        channel = make_channel("shop_false_score", name="فروشگاه")

        categorize_channels()

        channel.refresh_from_db()
        self.assertFalse(channel.is_shop)

    def test_non_commercial_link_does_not_mark_shop(self):
        self.keyword("فروشگاه", scores=(6, 0, 0), mode=Keyword.MatchMode.PREFIX)
        channel = make_channel("shop_false_category", name="فروشگاه")

        categorize_channels()

        channel.refresh_from_db()
        self.assertFalse(channel.is_shop)

    def test_excluded_commercial_link_does_not_mark_shop(self):
        commercial = Category.objects.create(
            name="فروشگاهی/تجاری", is_commercial=True
        )
        self.keyword(
            "فروشگاه", scores=(6, 0, 0), mode=Keyword.MatchMode.PREFIX, category=commercial
        )
        channel = make_channel("shop_excluded", name="فروشگاه")
        ChannelCategory.objects.create(
            channel=channel,
            category=commercial,
            score=0,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.MANUAL,
            is_excluded=True,
        )

        categorize_channels()

        channel.refresh_from_db()
        self.assertFalse(channel.is_shop)
        self.assertFalse(
            ChannelCategory.objects.filter(
                channel=channel,
                category=commercial,
                source_type=ChannelCategory.SourceType.AUTO,
            ).exists()
        )

    def test_manual_commercial_link_marks_shop(self):
        commercial = Category.objects.create(
            name="فروش دستی", is_commercial=True
        )
        channel = make_channel("shop_manual", name="چیز دیگر")
        ChannelCategory.objects.create(
            channel=channel,
            category=commercial,
            score=6,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.MANUAL,
        )

        categorize_channels()

        channel.refresh_from_db()
        self.assertTrue(channel.is_shop)


class ScoringTests(EngineTestBase):
    def test_source_scores_and_best_source(self):
        self.keyword("فروش", scores=(6, 4, 2))
        make_channel("scored", name="فروش", bio="فروش")

        categorize_channels()

        link = ChannelCategory.objects.get(channel__channel_id="scored")
        # name 6 + bio 4 = 10
        self.assertEqual(link.score, 10)
        self.assertEqual(link.source, ChannelCategory.Source.NAME)
        self.assertEqual(link.matched_keywords, ["فروش"])
        self.assertEqual(link.rank, 1)

    def test_post_limit_caps_repeated_posts_per_keyword(self):
        self.settings.posts_only_min_score = 0
        self.settings.save()
        self.keyword("فروش", scores=(0, 0, 2))
        make_channel(
            "posty",
            posts=[
                ("1", "فروش", Post.Kind.LATEST),
                ("2", "فروش", Post.Kind.LATEST),
                ("3", "فروش", Post.Kind.LATEST),
            ],
        )

        categorize_channels()

        link = ChannelCategory.objects.get(channel__channel_id="posty")
        # post_limit=2 → 2 × 2 = 4, not 6.
        self.assertEqual(link.score, 4)
        self.assertEqual(link.source, ChannelCategory.Source.POSTS)

    def test_penalty_in_posts_is_zero(self):
        self.settings.min_score = 0
        self.settings.save()
        self.keyword("اطلاع رسانی", scores=(-6, -4, 0))
        make_channel(
            "penalty_post",
            posts=[("1", "اطلاع رسانی", Post.Kind.LATEST)],
        )

        categorize_channels()

        self.assertFalse(
            ChannelCategory.objects.filter(channel__channel_id="penalty_post").exists()
        )

    def test_negative_scores_can_block_a_category(self):
        self.keyword("فروش", scores=(6, 0, 0))
        self.keyword("اطلاع رسانی", scores=(0, -4, 0))
        make_channel("penalized", name="فروش", bio="اطلاع رسانی")

        categorize_channels()

        # 6 (name) - 4 (bio) = 2, below the new default threshold of 3.
        self.assertFalse(
            ChannelCategory.objects.filter(channel__channel_id="penalized").exists()
        )

        self.settings.min_score = 2
        self.settings.save()
        categorize_channels()
        link = ChannelCategory.objects.get(channel__channel_id="penalized")
        self.assertEqual(link.score, 2)

    def test_min_score_threshold(self):
        self.keyword("ضعیف", scores=(3, 2, 1))
        make_channel("weak", bio="ضعیف")

        categorize_channels()
        self.assertFalse(ChannelCategory.objects.filter(channel__channel_id="weak").exists())

        self.settings.min_score = 2
        self.settings.save()
        categorize_channels()
        link = ChannelCategory.objects.get(channel__channel_id="weak")
        self.assertEqual(link.score, 2)

    def test_multiple_categories_match_one_channel(self):
        other = Category.objects.create(name="دسته دوم")
        self.keyword("فروش", scores=(6, 4, 2))
        self.keyword("خبر", scores=(6, 4, 2), category=other)
        make_channel("multi", name="فروش خبر")

        categorize_channels()

        self.assertEqual(
            ChannelCategory.objects.filter(channel__channel_id="multi").count(), 2
        )

    def test_same_post_in_latest_and_older_is_counted_once(self):
        self.settings.posts_only_min_score = 0
        self.settings.save()
        self.keyword("فروش", scores=(0, 0, 4))
        make_channel(
            "same_post",
            posts=[
                ("42", "فروش", Post.Kind.LATEST),
                ("42", "فروش", Post.Kind.OLDER),
            ],
        )

        categorize_channels()

        link = ChannelCategory.objects.get(channel__channel_id="same_post")
        self.assertEqual(link.score, 4)
        self.assertEqual(link.source, ChannelCategory.Source.POSTS)

    def test_manual_and_excluded_links_survive_recategorization(self):
        manual_category = Category.objects.create(name="دستی")
        excluded_category = Category.objects.create(name="مستثنی")
        self.keyword("فروش", scores=(6, 4, 2))
        self.keyword("فروش", scores=(6, 4, 2), category=excluded_category)
        channel = make_channel("protected", name="فروش")

        manual = ChannelCategory.objects.create(
            channel=channel,
            category=manual_category,
            score=9,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.MANUAL,
        )
        excluded = ChannelCategory.objects.create(
            channel=channel,
            category=excluded_category,
            score=0,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.MANUAL,
            is_excluded=True,
        )

        categorize_channels()

        self.assertTrue(ChannelCategory.objects.filter(pk=manual.pk).exists())
        self.assertTrue(ChannelCategory.objects.filter(pk=excluded.pk).exists())
        self.assertTrue(
            ChannelCategory.objects.filter(
                channel=channel, category=self.category, source_type="auto"
            ).exists()
        )
        self.assertFalse(
            ChannelCategory.objects.filter(
                channel=channel, category=excluded_category, source_type="auto"
            ).exists()
        )

    def test_only_uncategorized_skips_channels_with_a_link(self):
        self.keyword("فروش", scores=(6, 4, 2))
        linked = make_channel("linked", name="فروش")
        make_channel("new_one", name="فروش")
        ChannelCategory.objects.create(
            channel=linked,
            category=self.category,
            score=1,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.MANUAL,
        )

        report = categorize_channels(only_uncategorized=True)

        self.assertEqual(report.total_channels, 1)
        self.assertEqual(
            ChannelCategory.objects.filter(channel__channel_id="new_one").count(), 1
        )
        self.assertEqual(
            ChannelCategory.objects.filter(channel__channel_id="linked").count(), 1
        )

    def test_uncategorized_query_ignores_excluded_rows(self):
        channel = make_channel("only_excluded")
        ChannelCategory.objects.create(
            channel=channel,
            category=self.category,
            score=0,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.MANUAL,
            is_excluded=True,
        )

        self.assertTrue(uncategorized_channels().filter(pk=channel.pk).exists())


class FilterAndRankTests(EngineTestBase):
    def _three_categories(self):
        other = Category.objects.create(name="دوم")
        third = Category.objects.create(name="سوم")
        self.keyword("الف", scores=(10, 0, 0))
        self.keyword("ب", scores=(5, 0, 0), category=other)
        self.keyword("ج", scores=(4, 0, 0), category=third)
        make_channel("ranked", name="الف ب ج")
        return other, third

    def test_min_score_is_applied_before_relative_cutoff(self):
        other = Category.objects.create(name="دوم")
        self.keyword("الف", scores=(10, 0, 0))
        self.keyword("ب", scores=(2, 0, 0), category=other)
        make_channel("ordered", name="الف ب")
        self.settings.min_score = 3
        self.settings.relative_cutoff = 10
        self.settings.max_categories = 0
        self.settings.save()

        categorize_channels()

        links = ChannelCategory.objects.filter(channel__channel_id="ordered")
        self.assertEqual(links.count(), 1)
        self.assertEqual(links.get().category, self.category)

    def test_relative_cutoff_removes_weak_categories(self):
        other = Category.objects.create(name="دوم")
        self.keyword("الف", scores=(10, 0, 0))
        self.keyword("ب", scores=(4, 0, 0), category=other)
        make_channel("relative", name="الف ب")
        self.settings.min_score = 1
        self.settings.relative_cutoff = 50
        self.settings.max_categories = 0
        self.settings.save()

        categorize_channels()

        links = ChannelCategory.objects.filter(channel__channel_id="relative")
        self.assertEqual(links.count(), 1)
        self.assertEqual(links.get().category, self.category)

    def test_max_categories_keeps_top_and_sets_rank(self):
        self._three_categories()
        self.settings.min_score = 1
        self.settings.relative_cutoff = 0
        self.settings.max_categories = 2
        self.settings.save()

        categorize_channels()

        links = list(
            ChannelCategory.objects.filter(channel__channel_id="ranked").order_by("rank")
        )
        self.assertEqual(len(links), 2)
        self.assertEqual([link.rank for link in links], [1, 2])
        self.assertEqual([link.category.name for link in links], ["تست", "دوم"])
        self.assertFalse(
            ChannelCategory.objects.filter(
                channel__channel_id="ranked", category__name="سوم"
            ).exists()
        )

    def test_zero_max_categories_is_unlimited(self):
        self._three_categories()
        self.settings.min_score = 1
        self.settings.relative_cutoff = 0
        self.settings.max_categories = 0
        self.settings.save()

        categorize_channels()

        self.assertEqual(
            ChannelCategory.objects.filter(channel__channel_id="ranked").count(), 3
        )


class PreviewTests(EngineTestBase):
    def test_preview_does_not_write_and_reports_histogram(self):
        self.keyword("فروش", scores=(6, 4, 2))
        make_channel("preview_one", name="فروش")
        make_channel("preview_none", name="چیز دیگر")
        before = ChannelCategory.objects.count()

        preview = preview_categorization(sample_size=10, seed=7)

        self.assertEqual(ChannelCategory.objects.count(), before)
        self.assertEqual(preview.sample_size, 2)
        self.assertEqual(preview.categorized, 1)
        self.assertEqual(preview.uncategorized, 1)
        self.assertEqual(
            {item["label"]: item["count"] for item in preview.histogram},
            {"0": 1, "1": 1, "2": 0, "3": 0, "4+": 0},
        )
        self.assertEqual(len(preview.random_channels), 2)
        self.assertEqual(preview.per_category[0]["name"], "تست")

    def test_preview_top_channels_are_sorted_by_category_count(self):
        other = Category.objects.create(name="دوم")
        self.keyword("فروش", scores=(6, 4, 2))
        self.keyword("خبر", scores=(6, 4, 2), category=other)
        make_channel("two_cats", name="فروش خبر")
        make_channel("one_cat", name="فروش")

        preview = preview_categorization(sample_size=10, seed=7)

        self.assertEqual(preview.top_channels[0]["channel_id"], "two_cats")
        self.assertEqual(len(preview.top_channels[0]["categories"]), 2)

    def test_preview_command_does_not_write(self):
        self.keyword("فروش", scores=(6, 4, 2))
        make_channel("command_preview", name="فروش")
        out = StringIO()

        call_command("categorize", "--preview", "10", stdout=out)

        self.assertIn("پیش‌نمایش", out.getvalue())
        self.assertEqual(ChannelCategory.objects.count(), 0)

    def test_preview_does_not_create_the_settings_row(self):
        CategorizationSettings.objects.all().delete()
        self.keyword("فروش", scores=(6, 4, 2))
        make_channel("no_settings_preview", name="فروش")

        preview = preview_categorization(sample_size=10, seed=7)

        self.assertEqual(preview.categorized, 1)
        self.assertEqual(CategorizationSettings.objects.count(), 0)


class PerformanceTests(TestCase):
    def test_ten_thousand_channels_are_categorized_quickly(self):
        settings = CategorizationSettings.load()
        settings.post_limit = 2
        settings.save()
        categories = [Category.objects.create(name=f"دسته {i}") for i in range(10)]
        for index, category in enumerate(categories):
            for suffix in range(2):
                Keyword.objects.create(
                    category=category,
                    phrase=f"کلیدواژه {index} {suffix}",
                    score_name=6,
                    score_bio=4,
                    score_posts=2,
                    match_mode=Keyword.MatchMode.CONTAINS,
                )

        channels = [
            Channel(
                channel_id=f"bulk_{number}",
                name="کانال آزمایشی",
                name_norm="کانال ازمایشی",
                bio_norm="کلیدواژه 0 0 و کلیدواژه 1 0",
            )
            for number in range(10_000)
        ]
        Channel.objects.bulk_create(channels, batch_size=1000)

        started = time.perf_counter()
        report = categorize_channels()
        elapsed = time.perf_counter() - started

        self.assertEqual(report.total_channels, 10_000)
        self.assertGreater(report.links_created, 0)
        self.assertLess(elapsed, 60, f"categorization took {elapsed:.1f}s")
