"""Model tests for categories, keywords and channel categories."""

from django.db import IntegrityError, transaction
from django.test import TestCase

from channels.models import Channel

from .models import Category, ChannelCategory, Keyword


class CategoryTests(TestCase):
    def test_defaults(self):
        category = Category.objects.create(name="فروشگاهی/تجاری")
        self.assertEqual(category.color, "#2f6fed")
        self.assertTrue(category.is_active)
        self.assertEqual(str(category), "فروشگاهی/تجاری")

    def test_name_is_unique(self):
        Category.objects.create(name="تکراری")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Category.objects.create(name="تکراری")

    def test_deleting_category_removes_keywords(self):
        category = Category.objects.create(name="حذف‌شدنی")
        Keyword.objects.create(category=category, phrase="تست")
        category.delete()
        self.assertEqual(Keyword.objects.count(), 0)


class KeywordTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="مذهبی")

    def test_defaults(self):
        keyword = Keyword.objects.create(category=self.category, phrase="محرم")
        self.assertEqual(keyword.match_mode, Keyword.MatchMode.PREFIX)
        self.assertEqual(
            (keyword.score_name, keyword.score_bio, keyword.score_posts),
            (6, 4, 2),
        )
        self.assertTrue(keyword.is_active)
        self.assertEqual(keyword.phrase_norm, "محرم")

    def test_phrase_norm_is_filled_on_save(self):
        keyword = Keyword.objects.create(category=self.category, phrase="آموزش‌آنلاین")
        self.assertEqual(keyword.phrase_norm, "اموزش انلاین")
        keyword.refresh_from_db()
        self.assertEqual(keyword.phrase_norm, "اموزش انلاین")

    def test_phrase_norm_is_updated_when_phrase_changes(self):
        keyword = Keyword.objects.create(category=self.category, phrase="قبل")
        keyword.phrase = "فروشگاه جدید"
        keyword.save()
        keyword.refresh_from_db()
        self.assertEqual(keyword.phrase_norm, "فروشگاه جدید")

    def test_phrase_norm_is_saved_with_update_fields(self):
        keyword = Keyword.objects.create(category=self.category, phrase="قدیمی")
        keyword.phrase = "عبارت تازه"
        keyword.save(update_fields=["phrase"])
        keyword.refresh_from_db()
        self.assertEqual(keyword.phrase_norm, "عبارت تازه")

    def test_search_variants_of_a_keyword_normalize_to_the_same_phrase(self):
        variants = [
            "آموزش آنلاین",
            "آموزش‌آنلاین",
            "آموزش  آنلاين",
            "اموزش آنلاین",
        ]
        for index, phrase in enumerate(variants):
            category = Category.objects.create(name=f"دسته {index}")
            Keyword.objects.create(category=category, phrase=phrase)
        self.assertEqual(
            set(Keyword.objects.values_list("phrase_norm", flat=True)),
            {"اموزش انلاین"},
        )

    def test_duplicate_phrase_in_the_same_category_is_rejected(self):
        Keyword.objects.create(category=self.category, phrase="آموزش")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Keyword.objects.create(category=self.category, phrase="آموزش‌")

    def test_negative_scores_are_allowed(self):
        keyword = Keyword.objects.create(
            category=self.category,
            phrase="اطلاع رسانی",
            score_name=-6,
            score_bio=-4,
            score_posts=0,
        )
        keyword.refresh_from_db()
        self.assertEqual(
            (keyword.score_name, keyword.score_bio, keyword.score_posts),
            (-6, -4, 0),
        )


class ChannelCategoryTests(TestCase):
    def setUp(self):
        self.channel = Channel.objects.create(channel_id="linked_channel")
        self.category = Category.objects.create(name="خبری و رسانه‌ای")

    def test_create_with_source(self):
        link = ChannelCategory.objects.create(
            channel=self.channel,
            category=self.category,
            score=6,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.MANUAL,
        )
        self.assertEqual(link.source_type, "manual")
        self.assertEqual(link.rank, 0)
        self.assertEqual(str(link), "linked_channel → خبری و رسانه‌ای")

    def test_channel_category_pair_is_unique(self):
        ChannelCategory.objects.create(
            channel=self.channel,
            category=self.category,
            source=ChannelCategory.Source.BIO,
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            ChannelCategory.objects.create(
                channel=self.channel,
                category=self.category,
                source=ChannelCategory.Source.POSTS,
            )

    def test_same_category_can_link_to_other_channels(self):
        other = Channel.objects.create(channel_id="other_channel")
        ChannelCategory.objects.create(
            channel=self.channel,
            category=self.category,
            source=ChannelCategory.Source.NAME,
        )
        ChannelCategory.objects.create(
            channel=other,
            category=self.category,
            source=ChannelCategory.Source.NAME,
        )
        self.assertEqual(self.category.channel_categories.count(), 2)

    def test_negative_score_is_allowed_for_penalties(self):
        link = ChannelCategory.objects.create(
            channel=self.channel,
            category=self.category,
            score=-4,
            source=ChannelCategory.Source.BIO,
        )
        link.refresh_from_db()
        self.assertEqual(link.score, -4)
