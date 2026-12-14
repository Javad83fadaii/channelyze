"""Stage 10 Work 0: inline keyword scores and match mode."""

from __future__ import annotations

from pathlib import Path

from django.test import TestCase
from django.urls import reverse

from .models import Category, Keyword


class InlineKeywordScoresTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="آموزشی")
        self.keyword = Keyword.objects.create(
            category=self.category,
            phrase="خیاطی",
            score_name=6,
            score_bio=4,
            score_posts=2,
        )

    def test_scores_and_match_mode_are_editable_inline(self):
        response = self.client.get(
            reverse(
                "categories:workspace_category_keywords",
                args=[self.category.pk],
            )
        )
        self.assertEqual(response.status_code, 200)
        html = response.json()["html"]
        self.assertIn('data-action="keyword-score"', html)
        self.assertIn('data-field="score_name"', html)
        self.assertIn('data-field="score_bio"', html)
        self.assertIn('data-field="score_posts"', html)
        self.assertIn('data-action="keyword-mode"', html)

    def test_scores_endpoint_updates_values_and_mode(self):
        response = self.client.post(
            reverse(
                "categories:workspace_keyword_scores",
                args=[self.keyword.pk],
            ),
            {
                "score_name": "2.5",
                "score_bio": "1.5",
                "score_posts": "0",
                "match_mode": "exact",
            },
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["type"], "custom")
        self.keyword.refresh_from_db()
        self.assertEqual(self.keyword.score_name, 2.5)
        self.assertEqual(self.keyword.score_bio, 1.5)
        self.assertEqual(self.keyword.score_posts, 0)
        self.assertEqual(self.keyword.match_mode, Keyword.MatchMode.EXACT)

    def test_scores_endpoint_can_update_one_field(self):
        response = self.client.post(
            reverse(
                "categories:workspace_keyword_scores",
                args=[self.keyword.pk],
            ),
            {"score_posts": "5"},
        )
        self.assertEqual(response.status_code, 200)
        self.keyword.refresh_from_db()
        self.assertEqual(self.keyword.score_posts, 5)
        self.assertEqual(self.keyword.score_name, 6)

    def test_scores_endpoint_rejects_bad_input(self):
        response = self.client.post(
            reverse(
                "categories:workspace_keyword_scores",
                args=[self.keyword.pk],
            ),
            {"score_name": "abc"},
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.post(
            reverse(
                "categories:workspace_keyword_scores",
                args=[self.keyword.pk],
            ),
            {"match_mode": "unknown"},
        )
        self.assertEqual(response.status_code, 400)

    def test_workspace_javascript_wires_the_score_endpoint(self):
        source = (
            Path(__file__).resolve().parent.parent
            / "static"
            / "js"
            / "workspace.js"
        ).read_text(encoding="utf-8")
        self.assertIn("scoresUrlTemplate", source)
        self.assertIn('action === "keyword-score"', source)
        self.assertIn('action === "keyword-mode"', source)
