"""Stage 6 tests for keyword match counts and bulk editing."""

from __future__ import annotations

from django.test import TestCase
from django.urls import reverse

from channels.models import Channel
from core.text import normalize_fa

from .engine import categorize_channels
from .models import Category, Keyword


class KeywordMatchCountTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="آموزشی", color="#123456")
        self.keyword = Keyword.objects.create(
            category=self.category,
            phrase="آموزش",
            score_name=6,
            score_bio=4,
            score_posts=2,
        )
        self.other_keyword = Keyword.objects.create(
            category=self.category,
            phrase="فروش",
            score_name=6,
            score_bio=4,
            score_posts=2,
        )

    def channel(self, channel_id, name="", bio=""):
        return Channel.objects.create(
            channel_id=channel_id,
            name=name,
            name_norm=normalize_fa(name),
            bio=bio,
            bio_norm=normalize_fa(bio),
        )

    def test_match_count_is_updated_after_full_categorization(self):
        self.channel("c1", name="آموزش خیاطی")
        self.channel("c2", bio="آموزش آنلاین")
        self.channel("c3", name="فروشگاه لباس")
        self.channel("c4", name="بی‌ربط")

        categorize_channels()

        self.keyword.refresh_from_db()
        self.other_keyword.refresh_from_db()
        self.assertEqual(self.keyword.match_count, 2)
        self.assertEqual(self.other_keyword.match_count, 1)

    def test_keyword_page_shows_and_sorts_match_count(self):
        low = Keyword.objects.create(
            category=self.category,
            phrase="مشترک کم",
            match_count=1,
        )
        high = Keyword.objects.create(
            category=self.category,
            phrase="مشترک زیاد",
            match_count=99,
        )

        response = self.client.get(
            reverse("categories:keywords"),
            {"q": "مشترک", "sort": "match_count", "dir": "desc"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "تعداد کانال")
        self.assertContains(response, low.phrase)
        self.assertContains(response, high.phrase)
        content = response.content.decode()
        self.assertLess(content.index(high.phrase), content.index(low.phrase))


class KeywordBulkEditTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="دسته یک", color="#111111")
        self.other_category = Category.objects.create(
            name="دسته دو", color="#222222"
        )
        self.a = Keyword.objects.create(
            category=self.category, phrase="الف", score_posts=2
        )
        self.b = Keyword.objects.create(
            category=self.category, phrase="ب", score_posts=2
        )
        self.c = Keyword.objects.create(
            category=self.category, phrase="ج", score_posts=2
        )

    def bulk(self, action, **extra):
        payload = {"selected": [self.a.pk, self.b.pk], "action": action}
        payload.update(extra)
        return self.client.post(reverse("categories:keyword_bulk_edit"), payload)

    def test_change_score_posts(self):
        response = self.bulk("score_posts", score_posts="0")
        self.assertEqual(response.status_code, 302)
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        self.c.refresh_from_db()
        self.assertEqual(self.a.score_posts, 0)
        self.assertEqual(self.b.score_posts, 0)
        self.assertEqual(self.c.score_posts, 2)

    def test_deactivate_selected(self):
        self.bulk("deactivate")
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        self.c.refresh_from_db()
        self.assertFalse(self.a.is_active)
        self.assertFalse(self.b.is_active)
        self.assertTrue(self.c.is_active)

    def test_move_selected_to_another_category(self):
        self.bulk("move", category=self.other_category.pk)
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        self.c.refresh_from_db()
        self.assertEqual(self.a.category, self.other_category)
        self.assertEqual(self.b.category, self.other_category)
        self.assertEqual(self.c.category, self.category)

    def test_unknown_action_changes_nothing(self):
        self.bulk("nonsense")
        self.a.refresh_from_db()
        self.assertEqual(self.a.score_posts, 2)
        self.assertTrue(self.a.is_active)

    def test_bulk_edit_requires_selection(self):
        response = self.client.post(
            reverse("categories:keyword_bulk_edit"),
            {"action": "deactivate"},
        )
        self.assertEqual(response.status_code, 302)
        self.a.refresh_from_db()
        self.assertTrue(self.a.is_active)
