"""Stage 8 tests: Excel/CSV export schema and channel-category projection."""

from __future__ import annotations

import csv
import io

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from categories.models import Category, ChannelCategory

from .exports import CATEGORY_SEPARATOR, EXPORT_HEADERS
from .models import Channel


class Stage8Base(TestCase):
    def make_channel(
        self,
        channel_id,
        *,
        name="",
        members=None,
        view_percent=None,
        status=Channel.Status.COMPLETE,
        is_shop=False,
    ):
        return Channel.objects.create(
            channel_id=channel_id,
            name=name or channel_id,
            members=members,
            view_percent=view_percent,
            status=status,
            is_shop=is_shop,
        )

    def make_category(self, name, color="#2f6fed", commercial=False):
        return Category.objects.create(
            name=name, color=color, is_commercial=commercial
        )

    def link(
        self,
        channel,
        category,
        *,
        rank,
        score=6,
        source_type=ChannelCategory.SourceType.AUTO,
        is_excluded=False,
    ):
        return ChannelCategory.objects.create(
            channel=channel,
            category=category,
            score=score,
            source="name",
            source_type=source_type,
            matched_keywords=[],
            rank=rank,
            level=ChannelCategory.Level.STRONG,
            is_excluded=is_excluded,
        )

    def excel_rows(self, query=None):
        response = self.client.get(
            reverse("channels:export", args=["xlsx"]), query or {}
        )
        self.assertEqual(response.status_code, 200)
        body = b"".join(response.streaming_content)
        workbook = load_workbook(io.BytesIO(body))
        worksheet = workbook.active
        return workbook, worksheet, list(worksheet.iter_rows(values_only=True))


class ExportWorkbookTests(Stage8Base):
    def setUp(self):
        self.main = self.make_category("فروشگاهی/تجاری", commercial=True)
        self.second = self.make_category("پوشاک و مد")
        self.third = self.make_category("خبری و رسانه‌ای")
        self.excluded = self.make_category("دسته حذف‌شده")
        self.channel = self.make_channel(
            "shop1",
            name="فروشگاه نمونه",
            members=1200,
            view_percent=42.5,
            is_shop=True,
        )
        self.link(
            self.channel,
            self.main,
            rank=1,
            score=8,
            source_type=ChannelCategory.SourceType.MANUAL,
        )
        self.link(self.channel, self.second, rank=2, score=6)
        self.link(self.channel, self.third, rank=3, score=5)
        self.link(
            self.channel,
            self.excluded,
            rank=4,
            score=9,
            source_type=ChannelCategory.SourceType.MANUAL,
            is_excluded=True,
        )

    def test_sheet_has_required_headers_and_one_row_per_channel(self):
        _, _, rows = self.excel_rows()
        self.assertEqual(list(rows[0]), EXPORT_HEADERS)
        self.assertEqual(
            EXPORT_HEADERS,
            [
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
            ],
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][0], "فروشگاه نمونه")
        self.assertEqual(rows[1][1], "shop1")

    def test_main_and_other_categories_follow_rank_and_skip_excluded(self):
        _, _, rows = self.excel_rows()
        row = rows[1]
        self.assertEqual(row[6], "فروشگاهی/تجاری")
        self.assertEqual(row[7], CATEGORY_SEPARATOR.join(["پوشاک و مد", "خبری و رسانه‌ای"]))
        self.assertEqual(row[8], "دستی")
        self.assertNotIn("دسته حذف‌شده", " ".join(str(value) for value in row))

    def test_numbers_are_written_as_numbers(self):
        _, _, rows = self.excel_rows()
        row = rows[1]
        self.assertIsInstance(row[2], int)
        self.assertEqual(row[2], 1200)
        self.assertIsInstance(row[4], float)
        self.assertEqual(row[4], 42.5)
        self.assertIsInstance(row[9], (int, float))
        self.assertEqual(float(row[9]), 8.0)

    def test_sheet_is_rtl_frozen_filtered_and_styled(self):
        workbook, worksheet, _ = self.excel_rows()
        self.assertEqual(worksheet.title, "کانال‌ها")
        self.assertTrue(worksheet.sheet_view.rightToLeft)
        self.assertEqual(worksheet.freeze_panes, "A2")
        self.assertEqual(worksheet.auto_filter.ref, "A1:J2")
        self.assertGreater(worksheet.column_dimensions["A"].width, 20)
        self.assertGreater(worksheet.column_dimensions["H"].width, 30)
        header = worksheet["A1"]
        self.assertEqual(header.font.name, "Vazirmatn")
        self.assertTrue(header.font.bold)
        self.assertEqual(header.fill.fgColor.rgb, "001F4E79")
        self.assertEqual(worksheet["A2"].font.name, "Vazirmatn")

    def test_csv_uses_the_same_columns(self):
        response = self.client.get(reverse("channels:export", args=["csv"]))
        body = b"".join(response.streaming_content)
        rows = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
        self.assertEqual(rows[0], EXPORT_HEADERS)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][1], "shop1")
        self.assertEqual(rows[1][6], "فروشگاهی/تجاری")
        self.assertEqual(rows[1][7], "پوشاک و مد، خبری و رسانه‌ای")


class ExportEdgeCaseTests(Stage8Base):
    def test_channel_without_rank_one_has_blank_main_and_type(self):
        channel = self.make_channel("norank", name="بدون اصلی", members=10)
        second = self.make_category("دوم")
        third = self.make_category("سوم")
        self.link(channel, second, rank=2)
        self.link(channel, third, rank=3)

        _, _, rows = self.excel_rows()
        row = rows[1]
        self.assertIsNone(row[6])
        self.assertEqual(row[7], "دوم، سوم")
        self.assertIsNone(row[8])
        self.assertIsNone(row[9])

    def test_channel_without_categories_has_blank_category_columns(self):
        self.make_channel("bare", name="بدون دسته", members=None)
        _, _, rows = self.excel_rows()
        row = rows[1]
        self.assertIsNone(row[2])
        self.assertIsNone(row[6])
        self.assertIsNone(row[7])
        self.assertIsNone(row[8])
        self.assertIsNone(row[9])

    def test_multiple_rank_one_prefers_the_manual_primary(self):
        channel = self.make_channel("dual", name="دو اصلی")
        auto = self.make_category("خودکار اصلی")
        manual = self.make_category("دستی اصلی")
        self.link(channel, auto, rank=1, score=9)
        self.link(
            channel,
            manual,
            rank=1,
            score=0,
            source_type=ChannelCategory.SourceType.MANUAL,
        )

        _, _, rows = self.excel_rows()
        row = rows[1]
        self.assertEqual(row[6], "دستی اصلی")
        self.assertIn("خودکار اصلی", row[7])
        self.assertEqual(row[8], "دستی")
        self.assertEqual(row[9], 0.0)

    def test_excluded_rank_one_is_not_exported(self):
        channel = self.make_channel("excludedmain", name="مستثنی اصلی")
        active = self.make_category("فعال")
        hidden = self.make_category("مخفی")
        self.link(channel, hidden, rank=1, is_excluded=True)
        self.link(channel, active, rank=2)

        _, _, rows = self.excel_rows()
        row = rows[1]
        self.assertIsNone(row[6])
        self.assertEqual(row[7], "فعال")
        self.assertNotIn("مخفی", " ".join(str(value) for value in row))

    def test_export_honours_the_current_query_filter(self):
        shop = self.make_channel("shop", name="فروشنده", is_shop=True)
        normal = self.make_channel("normal", name="عادی", is_shop=False)
        category = self.make_category("فروشگاه")
        self.link(shop, category, rank=1)
        self.link(normal, category, rank=1)

        _, _, rows = self.excel_rows({"shop": "yes"})
        self.assertEqual([row[1] for row in rows[1:]], ["shop"])

    def test_control_characters_do_not_break_the_workbook(self):
        channel = self.make_channel("ctrl", name="نام\u0000سالم")
        category = self.make_category("دسته")
        self.link(channel, category, rank=1)

        _, _, rows = self.excel_rows()
        self.assertEqual(rows[1][0], "نامسالم")
