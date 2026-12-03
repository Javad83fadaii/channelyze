"""Stage 9 tests: accessible, responsive list and detail presentation."""

from __future__ import annotations

from django.test import TestCase
from django.urls import reverse

from categories.models import Category, ChannelCategory
from core.text import normalize_fa

from .models import Channel, Post


class Stage9Base(TestCase):
    def setUp(self):
        self.categories = [
            Category.objects.create(name=f"دسته {index}", color="#2f6fed")
            for index in range(1, 5)
        ]
        self.channel = Channel.objects.create(
            channel_id="stage9",
            name="کانال نمونه",
            name_norm=normalize_fa("کانال نمونه"),
            bio="بیوی کانال نمونه",
            members=1000,
            view_percent=42.5,
            avg_views_old=300,
            status=Channel.Status.COMPLETE,
            is_shop=True,
        )
        for rank, category in enumerate(self.categories, start=1):
            ChannelCategory.objects.create(
                channel=self.channel,
                category=category,
                score=8 - rank,
                source=ChannelCategory.Source.NAME,
                source_type=ChannelCategory.SourceType.AUTO,
                matched_keywords=["تست"] if rank == 1 else [],
                rank=rank,
                level=ChannelCategory.Level.STRONG,
            )
        self.excluded = Category.objects.create(name="حذف‌شده", color="#b42318")
        ChannelCategory.objects.create(
            channel=self.channel,
            category=self.excluded,
            score=0,
            source=ChannelCategory.Source.NAME,
            source_type=ChannelCategory.SourceType.MANUAL,
            matched_keywords=[],
            rank=0,
            level=ChannelCategory.Level.STRONG,
            is_excluded=True,
        )
        Post.objects.create(
            channel=self.channel,
            post_id="p1",
            text="متن پست نمونه",
            text_norm=normalize_fa("متن پست نمونه"),
            views=300,
            kind=Post.Kind.LATEST,
        )

    def list_response(self, **params):
        return self.client.get(reverse("channels:list"), params)

    def detail_response(self):
        return self.client.get(
            reverse("channels:detail", args=[self.channel.channel_id])
        )


class ListPresentationTests(Stage9Base):
    def test_result_panel_has_live_regions_and_timing_metadata(self):
        response = self.list_response()
        self.assertContains(response, 'id="results-panel"')
        self.assertContains(response, 'id="active-filters"')
        self.assertContains(response, 'id="result-count"')
        self.assertContains(response, 'aria-live="polite"')
        self.assertContains(response, 'id="result-time" data-elapsed="')
        self.assertContains(response, 'id="result-foot" data-elapsed="')

    def test_table_headers_are_accessible_and_sortable(self):
        html = self.list_response().content.decode()
        self.assertIn('scope="col"', html)
        self.assertIn('aria-label="مرتب‌سازی بر اساس تعداد اعضا"', html)
        self.assertIn('data-sort="members"', html)
        self.assertIn('data-label="نام"', html)
        self.assertIn('data-label="دسته‌ها"', html)

    def test_rows_use_progressive_number_formatting_and_badges(self):
        response = self.list_response()
        self.assertContains(response, 'data-format="compact" data-raw="1000"')
        self.assertContains(response, 'data-format="percent" data-raw="42.5"')
        self.assertContains(response, "status-badge status-complete")
        self.assertContains(response, "badge badge-shop")
        self.assertContains(response, "cat-more")
        self.assertContains(response, "+1")

    def test_empty_state_offers_a_clear_action(self):
        response = self.list_response(q="هیچ‌چیز-پیدا-نمی‌شود")
        self.assertContains(response, "کانالی با این فیلترها پیدا نشد")
        self.assertContains(response, "empty-state")
        self.assertContains(response, "data-clear-all")
        self.assertContains(response, "پاک کردن فیلترها")


class DetailPresentationTests(Stage9Base):
    def test_detail_has_stat_cards_copy_control_and_toast_region(self):
        response = self.detail_response()
        self.assertContains(response, "detail-stat-bar")
        self.assertContains(response, "detail-stat-value")
        self.assertContains(response, "copy-channel-id")
        self.assertContains(response, 'aria-label="کپی شناسه کانال"')
        self.assertContains(response, 'id="detail-flash"')
        self.assertContains(response, 'role="status"')
        self.assertContains(response, 'aria-live="polite"')

    def test_bio_is_collapsible_and_numbers_remain_available_to_javascript(self):
        response = self.detail_response()
        self.assertContains(response, '<details class="bio-box"')
        self.assertContains(response, 'data-format="number" data-raw="1000"')
        self.assertContains(response, 'data-format="percent" data-raw="42.50"')
        self.assertContains(response, 'data-format="ratio" data-raw="30.0"')
        self.assertContains(response, "نسبت به اعضا: 30.0٪")
        self.assertContains(response, "ratio-track")
        self.assertContains(response, "ratio-fill")

    def test_category_table_has_keyword_chips_and_accessible_actions(self):
        response = self.detail_response()
        self.assertContains(response, "detail-cat-table")
        self.assertContains(response, 'scope="col"')
        self.assertContains(response, "kw-chip")
        self.assertContains(response, "تست")
        self.assertContains(response, 'data-action="remove"')
        self.assertContains(response, 'aria-label="حذف دسته دسته 1"')
        self.assertContains(response, "detail-excluded")
        self.assertContains(response, "بازگردانی")
