"""Tests for the dynamic (mapping-driven) importer and dynamic UI.

The fixtures are generated on the fly with ``openpyxl`` so the tests do not
depend on extra sample files.  The real ``sample_200.csv`` is only read for the
acceptance test.
"""

import csv
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from categories.models import Category, Keyword
from channels.models import Channel, Post

from .field_specs import (
    DATA_CHANNELS,
    DATA_KEYWORDS,
    auto_map,
    detect_post_blocks,
    missing_required,
)
from .keyword_service import import_keywords_table
from .mapping import build_mapping, guess_percent_unit, mapping_from_template
from .models import ImportJob, MappingTemplate
from .readers import (
    ReaderError,
    describe,
    detect_delimiter,
    detect_encoding,
    iter_rows,
    list_sheets,
)
from .services import ImportValidationError, import_channels

SAMPLE_PATH = Path(settings.DATA_INPUT_DIR) / "sample_200.csv"

POST_PARTS = ("شناسه", "متن", "بازدید", "زمان انتشار", "فورواردی")


def require_sample(testcase):
    if not SAMPLE_PATH.is_file():
        testcase.skipTest("data_input/sample_200.csv موجود نیست")


def write_csv_file(path: Path, headers, rows, *, encoding="utf-8-sig", delimiter=","):
    with path.open("w", encoding=encoding, newline="") as handle:
        writer = csv.writer(handle, delimiter=delimiter)
        writer.writerow(headers)
        writer.writerows(rows)
    return path


def write_xlsx(path: Path, sheets, *, first_default=False):
    """Create an xlsx from ``[(sheet_name, rows), ...]``."""
    workbook = Workbook()
    if not first_default:
        workbook.remove(workbook.active)
    for name, rows in sheets:
        worksheet = workbook.create_sheet(name)
        for row in rows:
            values = []
            for value in row:
                if isinstance(value, str):
                    value = ILLEGAL_CHARACTERS_RE.sub("", value)
                values.append("" if value is None else value)
            worksheet.append(values)
    workbook.save(path)
    return path


class DynamicTestBase(TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.data_input = self.root / "data_input"
        self.backups = self.root / "backups"
        self.logs = self.root / "logs"
        for folder in (self.data_input, self.backups, self.logs):
            folder.mkdir()
        self.settings_override = override_settings(
            DATA_INPUT_DIR=self.data_input,
            BACKUPS_DIR=self.backups,
            LOGS_DIR=self.logs,
            IMPORTER_SYNC_JOBS=True,
        )
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)


# --- Readers ----------------------------------------------------------------


class ReaderTests(DynamicTestBase):
    def test_cp1256_semicolon_detected_and_imported(self):
        path = self.data_input / "cp.csv"
        # «مرحبا» cannot be UTF-8, so cp1256 detection is exercised.
        raw = "channel_id;name;members;bio\ncp1265;Test;10;مرحبا\n".encode("cp1256")
        path.write_bytes(raw)
        self.assertEqual(detect_encoding(path), "cp1256")
        info = describe(path)
        self.assertEqual(info.encoding, "cp1256")
        self.assertEqual(info.delimiter, ";")
        self.assertEqual(info.headers, ["channel_id", "name", "members", "bio"])

        report = import_channels(path)
        self.assertEqual(report.created, 1)
        self.assertEqual(Channel.objects.get(channel_id="cp1265").bio, "مرحبا")

    def test_utf16_tab_detected(self):
        path = self.data_input / "tab.csv"
        write_csv_file(
            path,
            ["channel_id", "name", "members"],
            [["tabby", "تب", "۵"]],
            encoding="utf-16",
            delimiter="\t",
        )
        self.assertEqual(detect_encoding(path), "utf-16")
        self.assertEqual(detect_delimiter("a\tb\tc"), "\t")
        info = describe(path)
        self.assertEqual(info.encoding, "utf-16")
        self.assertEqual(info.delimiter, "\t")
        report = import_channels(path)
        self.assertEqual(report.created, 1)
        self.assertEqual(Channel.objects.get(channel_id="tabby").members, 5)

    def test_legacy_xls_gets_persian_instructions(self):
        from .readers import kind_for

        with self.assertRaises(ReaderError) as caught:
            kind_for("old.xls")
        self.assertIn("xlsx", str(caught.exception))
        self.assertIn("ذخیره", str(caught.exception))

    def test_multiple_sheets_and_non_first_header_row(self):
        path = self.data_input / "multi.xlsx"
        write_xlsx(
            path,
            [
                ("یادداشت", [["این شیت داده نیست"]]),
                (
                    "کانال‌ها",
                    [
                        ["گزارش استخراج"],
                        ["تاریخ: امروز"],
                        ["شناسه کانال", "نام کانال", "تعداد اعضا"],
                        ["multi", "چندشیت", 120],
                    ],
                ),
            ],
        )
        self.assertIn("کانال‌ها", list_sheets(path))
        info = describe(path, header_row=3)
        self.assertEqual(info.sheet, "کانال‌ها")
        self.assertEqual(info.headers, ["شناسه کانال", "نام کانال", "تعداد اعضا"])
        self.assertEqual(info.preview[0][0], 4)

        report = import_channels(
            path, source={"sheet": "کانال‌ها", "header_row": 3}
        )
        self.assertEqual(report.created, 1)
        self.assertEqual(Channel.objects.get(channel_id="multi").members, 120)

    def test_xlsx_is_opened_in_read_only_streaming_mode(self):
        path = self.data_input / "stream.xlsx"
        write_xlsx(
            path,
            [
                (
                    "داده",
                    [
                        ["شناسه کانال", "نام کانال", "تعداد اعضا"],
                        *[[f"c{index}", f"کانال {index}", index] for index in range(500)],
                    ],
                )
            ],
        )
        original = load_workbook
        calls = []

        def spy(*args, **kwargs):
            calls.append(kwargs)
            return original(*args, **kwargs)

        with mock.patch("openpyxl.load_workbook", side_effect=spy):
            report = import_channels(path, dry_run=True)

        self.assertEqual(report.total_rows, 500)
        self.assertTrue(calls)
        self.assertTrue(all(call.get("read_only") is True for call in calls))


# --- Automatic mapping ------------------------------------------------------


class AutoMapTests(DynamicTestBase):
    def test_persian_and_english_headers_are_mapped(self):
        persian = [
            "شناسه کانال",
            "نام کانال",
            "تعداد اعضا",
            "بیو",
            "نرخ بازدید",
            "وضعیت",
            "زمان استخراج",
            "توضیحات",
        ]
        mapped = auto_map(persian, DATA_CHANNELS)
        self.assertEqual(mapped["channel_id"], "شناسه کانال")
        self.assertEqual(mapped["name"], "نام کانال")
        self.assertEqual(mapped["members"], "تعداد اعضا")
        self.assertEqual(mapped["bio"], "بیو")
        self.assertEqual(mapped["view_rate"], "نرخ بازدید")
        self.assertEqual(mapped["status"], "وضعیت")
        self.assertEqual(mapped["note"], "توضیحات")

        english = ["channel id", "Channel Name", "Members", "Bio", "Status"]
        mapped = auto_map(english, DATA_CHANNELS)
        self.assertEqual(mapped["channel_id"], "channel id")
        self.assertEqual(mapped["name"], "Channel Name")
        self.assertEqual(mapped["members"], "Members")
        self.assertEqual(mapped["bio"], "Bio")
        self.assertEqual(mapped["status"], "Status")

    def test_sample_headers_map_completely(self):
        require_sample(self)
        with SAMPLE_PATH.open(encoding="utf-8-sig", newline="") as handle:
            headers = list(csv.reader(handle))[0]
        mapping = build_mapping(headers, DATA_CHANNELS)
        self.assertEqual(missing_required(mapping, DATA_CHANNELS), [])
        self.assertEqual(mapping["fields"]["view_percent"], "درصد بازدید")
        self.assertEqual(len(mapping["post_blocks"]), 6)

    def test_mandatory_field_blocks_the_import(self):
        path = write_csv_file(
            self.data_input / "no_members.csv",
            ["شناسه کانال", "نام کانال"],
            [["nope", "بدون اعضا"]],
        )
        mapping = build_mapping(["شناسه کانال", "نام کانال"], DATA_CHANNELS)
        self.assertEqual(missing_required(mapping, DATA_CHANNELS), ["تعداد اعضا"])
        with self.assertRaises(ImportValidationError) as caught:
            import_channels(path, mapping=mapping)
        self.assertIn("تعداد اعضا", str(caught.exception))
        self.assertEqual(Channel.objects.count(), 0)

    def test_incomplete_file_with_only_required_columns(self):
        path = write_csv_file(
            self.data_input / "minimal.csv",
            ["شناسه کانال", "نام کانال", "تعداد اعضا"],
            [["minimal", "کمینه", "42"]],
        )
        report = import_channels(path)
        channel = Channel.objects.get(channel_id="minimal")
        self.assertEqual(report.post_blocks, 0)
        self.assertEqual(report.posts_created, 0)
        self.assertEqual(channel.bio, "")
        self.assertEqual(channel.status, Channel.Status.COMPLETE)
        self.assertIsNone(channel.view_percent)
        self.assertEqual(channel.members, 42)

    def test_reordered_xlsx_matches_the_csv_result(self):
        require_sample(self)
        with SAMPLE_PATH.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            rows = [next(reader) for _ in range(3)]
            headers = list(reader.fieldnames or [])
        # Keep a meaningful subset and reverse the column order.
        keep = [
            name
            for name in headers
            if name
            in {
                "شناسه کانال",
                "نام کانال",
                "تعداد اعضا",
                "درصد بازدید",
                "میانگین بازدید سه پست قدیمی",
                "زمان استخراج",
                "وضعیت",
            }
            or "پست آخر" in name
        ]
        reversed_keep = list(reversed(keep))
        xlsx_rows = [reversed_keep]
        for row in rows:
            xlsx_rows.append([row[name] for name in reversed_keep])
        path = write_xlsx(self.data_input / "reordered.xlsx", [("داده", xlsx_rows)])

        report = import_channels(path)

        self.assertEqual(report.total_rows, 3)
        self.assertEqual(report.created, 3)
        for row in rows:
            channel = Channel.objects.get(channel_id=row["شناسه کانال"].strip())
            self.assertEqual(channel.members, int(row["تعداد اعضا"]))
            raw_percent = row["درصد بازدید"].strip()
            if raw_percent:
                self.assertAlmostEqual(
                    channel.view_percent, float(raw_percent), places=5
                )
            else:
                self.assertIsNone(channel.view_percent)
        self.assertEqual(Post.objects.count(), report.posts_created)
        self.assertGreater(report.posts_created, 0)

    def test_full_sample_as_reordered_xlsx(self):
        require_sample(self)
        with SAMPLE_PATH.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            rows = list(reader)
            headers = list(reader.fieldnames or [])
        columns = list(reversed(headers))
        data = [columns] + [[row[name] for name in columns] for row in rows]
        path = write_xlsx(self.data_input / "sample_full.xlsx", [("داده", data)])

        report = import_channels(path)

        self.assertEqual(report.total_rows, 200)
        self.assertEqual(report.created, 200)
        self.assertEqual(report.posts_created, 1136)
        self.assertEqual(Post.objects.filter(kind=Post.Kind.LATEST).count(), 573)
        self.assertEqual(Post.objects.filter(kind=Post.Kind.OLDER).count(), 563)

    def test_numeric_excel_ids_become_plain_strings(self):
        path = write_xlsx(
            self.data_input / "numbers.xlsx",
            [
                (
                    "داده",
                    [
                        [
                            "شناسه کانال",
                            "نام کانال",
                            "تعداد اعضا",
                            "پست 1 شناسه",
                            "پست 1 متن",
                        ],
                        [987654321.0, "عددی", 1000.0, 123456789.0, "متن"],
                    ],
                )
            ],
        )
        report = import_channels(path)
        self.assertEqual(report.created, 1)
        channel = Channel.objects.get(channel_id="987654321")
        self.assertEqual(channel.members, 1000)
        post = channel.posts.get()
        self.assertEqual(post.post_id, "123456789")
        self.assertNotIn(".0", post.post_id)
        self.assertNotIn("E", post.post_id.upper())


# --- Percent handling -------------------------------------------------------


class PercentTests(DynamicTestBase):
    def test_units_and_auto_guess(self):
        self.assertEqual(guess_percent_unit(["0.5", "0.25"]), "ratio")
        self.assertEqual(guess_percent_unit(["12.5", "0.5"]), "percent")
        self.assertEqual(guess_percent_unit(["۱٬۲"]), "percent")

        ratio_headers = ["شناسه کانال", "نام کانال", "تعداد اعضا", "درصد بازدید"]
        ratio = build_mapping(ratio_headers, DATA_CHANNELS)
        self.assertEqual(ratio["percent_unit"], "auto")

    def test_ratio_unit_is_converted_to_percent(self):
        path = write_csv_file(
            self.data_input / "ratio.csv",
            ["شناسه کانال", "نام کانال", "تعداد اعضا", "درصد بازدید"],
            [["ratio", "نسبت", "1000", "0.425"]],
        )
        mapping = build_mapping(
            ["شناسه کانال", "نام کانال", "تعداد اعضا", "درصد بازدید"],
            DATA_CHANNELS,
        )
        self.assertEqual(mapping["percent_unit"], "auto")
        import_channels(path, mapping=mapping)
        channel = Channel.objects.get(channel_id="ratio")
        self.assertAlmostEqual(channel.view_percent, 42.5)
        self.assertAlmostEqual(channel.view_rate, 0.425)

    def test_percent_is_computed_from_average_and_members(self):
        path = write_csv_file(
            self.data_input / "computed.csv",
            [
                "شناسه کانال",
                "نام کانال",
                "تعداد اعضا",
                "میانگین بازدید سه پست قدیمی",
            ],
            [["computed", "محاسبه", "1000", "300"]],
        )
        report = import_channels(path)
        channel = Channel.objects.get(channel_id="computed")
        self.assertAlmostEqual(channel.view_percent, 30.0)
        self.assertAlmostEqual(channel.view_rate, 0.3)
        self.assertEqual(report.view_percent_computed, 1)

    def test_percent_stays_null_without_both_inputs(self):
        path = write_csv_file(
            self.data_input / "null_percent.csv",
            ["شناسه کانال", "نام کانال", "تعداد اعضا", "میانگین بازدید سه پست قدیمی"],
            [["only_avg", "فقط میانگین", "", "300"]],
        )
        import_channels(path)
        channel = Channel.objects.get(channel_id="only_avg")
        self.assertIsNone(channel.view_percent)
        self.assertIsNone(channel.view_rate)


# --- Post blocks ------------------------------------------------------------


def block_headers(count, prefix="پست"):
    headers = []
    for number in range(1, count + 1):
        for part in POST_PARTS:
            headers.append(f"{prefix} {number} {part}")
    return headers


class PostBlockTests(DynamicTestBase):
    def test_ten_blocks_are_detected_and_imported(self):
        headers = block_headers(5, "پست آخر") + block_headers(5, "پست قبل ۲۴ ساعت")
        blocks = detect_post_blocks(headers)
        self.assertEqual(len(blocks), 10)
        self.assertEqual(sum(1 for block in blocks if block.kind == "latest"), 5)
        self.assertEqual(sum(1 for block in blocks if block.kind == "older"), 5)

        row = ["ten", "ده‌بلوک", "1000"]
        for number in range(5):
            row.extend([f"L{number}", f"آخر {number}", "10", "2026-01-01 10:00", "خیر"])
        for number in range(5):
            row.extend([f"O{number}", f"قدیمی {number}", "5", "2025-12-01 10:00", "بله"])
        path = write_csv_file(
            self.data_input / "ten.csv",
            ["شناسه کانال", "نام کانال", "تعداد اعضا"] + headers,
            [row],
        )
        report = import_channels(path)

        self.assertEqual(report.post_blocks, 10)
        self.assertEqual(report.posts_created, 10)
        self.assertEqual(Post.objects.filter(kind=Post.Kind.LATEST).count(), 5)
        self.assertEqual(Post.objects.filter(kind=Post.Kind.OLDER).count(), 5)
        positions = set(Post.objects.values_list("position", flat=True))
        self.assertEqual(positions, {1, 2, 3, 4, 5})

    def test_empty_middle_block_partial_block_and_synthetic_id(self):
        headers = [
            "شناسه کانال",
            "نام کانال",
            "تعداد اعضا",
            "پست 1 شناسه",
            "پست 1 متن",
            "پست 2 شناسه",
            "پست 2 متن",
            "پست 3 متن",
        ]
        # Block 2 is empty; block 3 has text but no id.
        row = ["partial", "جزئی", "10", "b1", "اول", "", "", "سوم بدون شناسه"]
        path = write_csv_file(self.data_input / "partial.csv", headers, [row])

        report = import_channels(path)

        self.assertEqual(report.posts_created, 2)
        self.assertEqual(report.auto_post_ids, 1)
        post = Post.objects.get(text="سوم بدون شناسه")
        self.assertTrue(post.post_id.startswith("auto-"))
        self.assertEqual(post.kind, Post.Kind.OTHER)

        # Re-import keeps the same stable synthetic id and never duplicates.
        import_channels(path)
        self.assertEqual(Post.objects.count(), 2)
        self.assertTrue(Post.objects.filter(post_id=post.post_id).exists())

    def test_posts_cap_reports_overflow(self):
        count = 55
        headers = block_headers(count)
        row = ["cap", "سقف", "1000"]
        for number in range(1, count + 1):
            row.extend([f"p{number}", f"متن {number}", "1", "", ""])
        path = write_csv_file(
            self.data_input / "cap.csv",
            ["شناسه کانال", "نام کانال", "تعداد اعضا"] + headers,
            [row],
        )

        report = import_channels(path)

        self.assertEqual(report.posts_created, 50)
        self.assertEqual(report.posts_over_cap, 5)
        self.assertEqual(Post.objects.count(), 50)

    def test_no_post_columns_is_allowed(self):
        path = write_csv_file(
            self.data_input / "nopost.csv",
            ["شناسه کانال", "نام کانال", "تعداد اعضا"],
            [["nopost", "بدون پست", "10"]],
        )
        report = import_channels(path)
        self.assertEqual(report.posts_created, 0)
        self.assertEqual(report.post_blocks, 0)

    def test_ten_blocks_and_detail_shows_first_two(self):
        headers = ["شناسه کانال", "نام کانال", "تعداد اعضا"]
        headers += block_headers(5, "پست آخر") + block_headers(5, "پست قبل ۲۴ ساعت")
        row = ["ten_detail", "ده‌بلوک", "1000"]
        for number in range(5):
            row += [f"L{number}", f"آخر {number}", "10", "2026-01-01 10:00", "خیر"]
        for number in range(5):
            row += [f"O{number}", f"قدیمی {number}", "5", "2025-12-01 10:00", "بله"]
        path = write_csv_file(self.data_input / "ten_detail.csv", headers, [row])
        import_channels(path)

        response = self.client.get(
            reverse("channels:detail", args=["ten_detail"])
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["post_count"], 10)
        self.assertEqual(len(response.context["visible_posts"]), 2)
        self.assertEqual(len(response.context["hidden_posts"]), 8)
        self.assertContains(response, "نمایش بقیه")
        self.assertContains(response, "۸ پست دیگر")

    def test_disabled_block_is_not_imported(self):
        headers = ["شناسه کانال", "نام کانال", "تعداد اعضا"]
        headers += block_headers(1, "پست آخر") + block_headers(1, "پست قبل ۲۴ ساعت")
        mapping = build_mapping(headers, DATA_CHANNELS)
        mapping["post_blocks"][1]["enabled"] = False
        row = ["disabled", "خاموش", "10"]
        row += ["l1", "آخر", "1", "", ""]
        row += ["o1", "قدیمی", "1", "", ""]
        path = write_csv_file(self.data_input / "disabled.csv", headers, [row])

        report = import_channels(path, mapping=mapping)

        self.assertEqual(report.posts_created, 1)
        self.assertEqual(Post.objects.get().kind, Post.Kind.LATEST)


# --- Templates --------------------------------------------------------------


class TemplateTests(DynamicTestBase):
    def test_default_template_covers_the_current_file(self):
        require_sample(self)
        template = MappingTemplate.objects.get(name="ساختار ۴۴ ستونی (نمونه فعلی)")
        with SAMPLE_PATH.open(encoding="utf-8-sig", newline="") as handle:
            headers = list(csv.reader(handle))[0]
        adapted = mapping_from_template(template.mapping, headers, DATA_CHANNELS)
        self.assertEqual(missing_required(adapted, DATA_CHANNELS), [])
        self.assertEqual(len(adapted["post_blocks"]), 6)

        target = self.data_input / "sample_200.csv"
        shutil.copy2(SAMPLE_PATH, target)
        response = self.client.get(
            reverse("importer:mapping"), {"file": target.name, "type": DATA_CHANNELS}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["can_start"])
        self.assertEqual(response.context["selected_template"], template)
        self.assertEqual(len(response.context["preview_rows"]), 10)

    def test_save_and_suggest_template_for_same_headers(self):
        path = write_csv_file(
            self.data_input / "small.csv",
            ["Channel ID", "Channel Name", "Members"],
            [["small", "کوچک", "12"]],
        )
        mapping = build_mapping(
            ["Channel ID", "Channel Name", "Members"], DATA_CHANNELS
        )
        response = self.client.post(
            reverse("importer:preview"),
            {
                "file_name": path.name,
                "data_type": DATA_CHANNELS,
                "mode": "upsert",
                "mapping_json": json.dumps(mapping, ensure_ascii=False),
                "save_template": "on",
                "template_name": "قالب کوچک",
            },
        )
        self.assertEqual(response.status_code, 302)
        template = MappingTemplate.objects.get(name="قالب کوچک")
        self.assertEqual(template.headers, ["Channel ID", "Channel Name", "Members"])
        self.assertTrue(template.header_fingerprint)

        page = self.client.get(
            reverse("importer:mapping"), {"file": path.name, "type": DATA_CHANNELS}
        )
        self.assertEqual(page.context["selected_template"], template)
        self.assertTrue(page.context["can_start"])

        job = ImportJob.objects.latest("pk")
        self.assertEqual(job.mapping["fields"]["channel_id"], "Channel ID")
        self.assertEqual(job.source_spec["kind"], "csv")

        self.client.post(
            reverse("importer:template_delete", args=[template.pk]),
            {"next": reverse("importer:index")},
        )
        self.assertFalse(MappingTemplate.objects.filter(pk=template.pk).exists())

    def test_template_survives_reordered_headers(self):
        template = MappingTemplate.objects.create(
            name="قالب جابجا",
            data_type=DATA_CHANNELS,
            mapping={
                "fields": {
                    "channel_id": "شناسه کانال",
                    "name": "نام کانال",
                    "members": "تعداد اعضا",
                }
            },
            headers=["شناسه کانال", "نام کانال", "تعداد اعضا"],
        )
        path = write_csv_file(
            self.data_input / "reorder.csv",
            ["تعداد اعضا", "نام کانال", "شناسه کانال"],
            [["99", "جابجا", "reorder"]],
        )
        adapted = mapping_from_template(
            template.mapping,
            ["تعداد اعضا", "نام کانال", "شناسه کانال"],
            DATA_CHANNELS,
        )
        report = import_channels(path, mapping=adapted)
        self.assertEqual(report.created, 1)
        channel = Channel.objects.get(channel_id="reorder")
        self.assertEqual(channel.name, "جابجا")
        self.assertEqual(channel.members, 99)


# --- Keyword wizard ---------------------------------------------------------


class KeywordTests(DynamicTestBase):
    def keyword_xlsx(self, name="keywords.xlsx"):
        return write_xlsx(
            self.data_input / name,
            [
                ("یادداشت", [["داده‌ای نیست"]]),
                (
                    "کلیدواژه‌ها",
                    [
                        ["دسته", "کلیدواژه", "نوع", "گروه"],
                        ["خرید", "ارزان", "قوی", "تجاری"],
                        ["خرید", "تخفیف", "ضعیف", "تجاری"],
                        ["ممنوع", "کلاهبرداری", "جریمه", "امنیت"],
                    ],
                ),
            ],
        )

    def test_keyword_wizard_auto_selects_sheet_and_defaults_scores(self):
        path = self.keyword_xlsx()
        response = self.client.get(
            reverse("importer:mapping"),
            {"file": path.name, "type": DATA_KEYWORDS},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["source"]["sheet"], "کلیدواژه‌ها")
        self.assertTrue(response.context["can_start"])
        self.assertEqual(
            response.context["mapping"]["fields"]["category"], "دسته"
        )
        self.assertEqual(
            response.context["mapping"]["fields"]["phrase"], "کلیدواژه"
        )

        report = import_keywords_table(path)
        self.assertEqual(report.rows, 3)
        self.assertEqual(report.categories_created, 2)
        self.assertEqual(report.created, 3)
        strong = Keyword.objects.get(phrase="ارزان")
        self.assertEqual((strong.score_name, strong.score_bio, strong.score_posts), (6, 4, 2))
        weak = Keyword.objects.get(phrase="تخفیف")
        self.assertEqual((weak.score_name, weak.score_bio, weak.score_posts), (3, 2, 1))
        penalty = Keyword.objects.get(phrase="کلاهبرداری")
        self.assertEqual(
            (penalty.score_name, penalty.score_bio, penalty.score_posts), (-6, -4, 0)
        )

    def test_keyword_category_and_phrase_are_mandatory(self):
        path = write_csv_file(
            self.data_input / "bad_keywords.csv", ["دسته"], [["خرید"]]
        )
        mapping = build_mapping(["دسته"], DATA_KEYWORDS)
        self.assertIn("کلیدواژه", missing_required(mapping, DATA_KEYWORDS))
        with self.assertRaises(Exception) as caught:
            import_keywords_table(path, mapping=mapping)
        self.assertIn("کلیدواژه", str(caught.exception))

    def test_keyword_wizard_default_type_when_no_scores_or_type(self):
        path = write_csv_file(
            self.data_input / "plain_keywords.csv",
            ["دسته", "کلیدواژه"],
            [["عمومی", "نمونه"]],
        )
        mapping = build_mapping(["دسته", "کلیدواژه"], DATA_KEYWORDS)
        mapping["keyword_default_type"] = "weak"
        report = import_keywords_table(path, mapping=mapping)
        self.assertEqual(report.created, 1)
        keyword = Keyword.objects.get(phrase="نمونه")
        self.assertEqual((keyword.score_name, keyword.score_bio, keyword.score_posts), (3, 2, 1))

    def test_keyword_add_and_replace_modes(self):
        path = write_csv_file(
            self.data_input / "add_replace.csv",
            ["دسته", "کلیدواژه"],
            [["دسته", "واژه"]],
        )
        first = import_keywords_table(path)
        second = import_keywords_table(path)
        self.assertEqual(first.created, 1)
        self.assertEqual(second.created, 0)
        self.assertEqual(second.duplicates, 1)
        self.assertEqual(Keyword.objects.count(), 1)

        replaced = import_keywords_table(path, mode="replace")
        self.assertEqual(replaced.deleted, 1)
        self.assertEqual(Keyword.objects.count(), 1)


# --- Commands ---------------------------------------------------------------


class CommandTests(DynamicTestBase):
    def run_command(self, *args, **options):
        from io import StringIO

        out = StringIO()
        call_command("import_channels", *args, stdout=out, stderr=StringIO(), **options)
        return out.getvalue()

    def channel_xlsx(self, name="sheet_data.xlsx"):
        return write_xlsx(
            self.data_input / name,
            [
                ("پیش‌فرض", [["بی‌ربط"]]),
                (
                    "داده",
                    [
                        ["شناسه کانال", "نام کانال", "تعداد اعضا"],
                        ["sheet_cmd", "از شیت", "77"],
                    ],
                ),
            ],
        )

    def test_sheet_and_template_options(self):
        path = self.channel_xlsx()
        template = MappingTemplate.objects.create(
            name="قالب فرمان",
            data_type=DATA_CHANNELS,
            mapping={
                "fields": {
                    "channel_id": "شناسه کانال",
                    "name": "نام کانال",
                    "members": "تعداد اعضا",
                }
            },
            headers=["شناسه کانال", "نام کانال", "تعداد اعضا"],
        )
        output = self.run_command(
            path.name, sheet="داده", mapping=template.name
        )
        self.assertIn("ایمپورت", output)
        self.assertEqual(Channel.objects.get(channel_id="sheet_cmd").members, 77)

    def test_mapping_json_file_option(self):
        path = write_csv_file(
            self.data_input / "json_map.csv",
            ["A", "B", "C"],
            [["json_cmd", "نام", "33"]],
        )
        mapping_path = self.root / "mapping.json"
        mapping_path.write_text(
            json.dumps(
                {
                    "fields": {
                        "channel_id": "A",
                        "name": "B",
                        "members": "C",
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.run_command(path.name, mapping=str(mapping_path))
        self.assertEqual(Channel.objects.get(channel_id="json_cmd").members, 33)

    def test_missing_mandatory_column_has_clear_command_error(self):
        path = write_csv_file(
            self.data_input / "missing_cmd.csv",
            ["شناسه کانال", "نام کانال"],
            [["x", "y"]],
        )
        with self.assertRaises(CommandError) as caught:
            self.run_command(path.name)
        self.assertIn("تعداد اعضا", str(caught.exception))

    def test_import_keywords_command_with_sheet_and_template(self):
        path = write_xlsx(
            self.data_input / "kw_cmd.xlsx",
            [
                ("یادداشت", [["x"]]),
                (
                    "کلمات",
                    [
                        ["دسته", "کلیدواژه", "نوع"],
                        ["دسته فرمان", "کلمه فرمان", "قوی"],
                    ],
                ),
            ],
        )
        MappingTemplate.objects.create(
            name="قالب کلمات",
            data_type=DATA_KEYWORDS,
            mapping={
                "fields": {
                    "category": "دسته",
                    "phrase": "کلیدواژه",
                    "type": "نوع",
                }
            },
            headers=["دسته", "کلیدواژه", "نوع"],
        )
        from io import StringIO

        out = StringIO()
        call_command(
            "import_keywords",
            path.name,
            sheet="کلمات",
            mapping="قالب کلمات",
            stdout=out,
            stderr=StringIO(),
        )
        self.assertIn("کلیدواژه‌های جدید", out.getvalue())
        self.assertTrue(Keyword.objects.filter(phrase="کلمه فرمان").exists())


# --- Error file row numbers -------------------------------------------------


class ErrorRowTests(DynamicTestBase):
    def test_csv_error_uses_the_original_row_number(self):
        path = self.data_input / "row.csv"
        path.write_text(
            "توضیح\nشناسه کانال,نام کانال,تعداد اعضا\ngood,خوب,10\nbad,بد,خیلی زیاد\n",
            encoding="utf-8-sig",
        )
        report = import_channels(path, source={"header_row": 2})
        self.assertEqual(report.rejected, 1)
        content = Path(report.errors_file).read_text(encoding="utf-8-sig")
        self.assertIn("4", content)
        self.assertIn("bad", content)

    def test_xlsx_error_uses_the_sheet_row_number(self):
        path = write_xlsx(
            self.data_input / "row.xlsx",
            [
                (
                    "داده",
                    [
                        ["یادداشت"],
                        ["شناسه کانال", "نام کانال", "تعداد اعضا"],
                        ["ok", "خوب", "10"],
                        ["bad", "بد", "نامعتبر"],
                    ],
                )
            ],
        )
        report = import_channels(
            path, source={"sheet": "داده", "header_row": 2}
        )
        self.assertEqual(report.rejected, 1)
        content = Path(report.errors_file).read_text(encoding="utf-8-sig")
        self.assertIn("4", content)
        self.assertIn("bad", content)


# --- Dynamic channel detail and list ---------------------------------------


class DynamicDetailTests(DynamicTestBase):
    def make_channel(self, **overrides):
        values = {
            "channel_id": "detail",
            "name": "جزئیات",
            "bio": "بیو",
            "members": 1000,
            "view_percent": 10,
            "status": Channel.Status.COMPLETE,
            "note": "یادداشت",
            "result_type": "استخراج",
        }
        values.update(overrides)
        return Channel.objects.create(**values)

    def add_post(self, channel, post_id, kind, *, text, position=1, views=10):
        return Post.objects.create(
            channel=channel,
            post_id=post_id,
            text=text,
            text_norm=text,
            views=views,
            kind=kind,
            position=position,
        )

    def test_first_two_posts_and_expand_button(self):
        channel = self.make_channel()
        self.add_post(channel, "1", Post.Kind.LATEST, text="یک", position=1)
        self.add_post(channel, "2", Post.Kind.LATEST, text="دو", position=2)
        self.add_post(channel, "3", Post.Kind.OLDER, text="سه", position=3)
        self.add_post(channel, "4", Post.Kind.OTHER, text="چهار", position=4)

        response = self.client.get(reverse("channels:detail", args=[channel.channel_id]))

        self.assertEqual(len(response.context["visible_posts"]), 2)
        self.assertEqual(len(response.context["hidden_posts"]), 2)
        self.assertTrue(response.context["has_more_posts"])
        self.assertContains(response, "نمایش بقیه")
        self.assertContains(response, 'id="more-posts"')
        self.assertContains(response, "آخر")
        self.assertContains(response, "قدیمی‌تر")
        self.assertContains(response, "دیگر")

    def test_single_post_has_no_expand_button(self):
        channel = self.make_channel()
        self.add_post(channel, "1", Post.Kind.LATEST, text="تنها")
        response = self.client.get(reverse("channels:detail", args=[channel.channel_id]))
        self.assertEqual(len(response.context["visible_posts"]), 1)
        self.assertFalse(response.context["has_more_posts"])
        self.assertNotContains(response, 'id="more-posts"')

    def test_absent_sections_and_stats_are_hidden(self):
        channel = self.make_channel(
            channel_id="empty_detail",
            name="خالی",
            bio="",
            members=None,
            view_percent=None,
            status="",
            note="",
            result_type="",
        )
        response = self.client.get(reverse("channels:detail", args=[channel.channel_id]))

        self.assertNotContains(response, "بیوی خام")
        self.assertNotContains(response, 'id="detail-posts"')
        self.assertNotContains(response, "درصد بازدید")
        self.assertNotContains(response, "زمان استخراج")
        self.assertNotContains(response, "نوع نتیجه")
        self.assertNotContains(response, "توضیحات")

    def test_list_hides_unavailable_filters_columns_and_scopes(self):
        Channel.objects.create(
            channel_id="plain",
            name="ساده",
            members=5,
            bio="",
            status="",
            view_percent=None,
        )
        response = self.client.get(reverse("channels:list"))

        self.assertContains(response, "در دسترس بودن داده")
        self.assertNotContains(response, 'name="vmin"')
        self.assertNotContains(response, 'value="bio"')
        self.assertNotContains(response, 'value="posts"')
        self.assertNotContains(response, 'data-column="view_percent"')
        self.assertNotContains(response, 'data-column="status"')
        self.assertNotContains(response, 'data-column="bio"')

    def test_list_shows_filters_when_data_exists(self):
        channel = Channel.objects.create(
            channel_id="rich",
            name="غنی",
            members=10,
            bio="بیو",
            status=Channel.Status.COMPLETE,
            view_percent=5,
        )
        Post.objects.create(
            channel=channel,
            post_id="1",
            text="پست",
            text_norm="پست",
            kind=Post.Kind.LATEST,
        )
        response = self.client.get(reverse("channels:list"))

        self.assertContains(response, 'name="vmin"')
        self.assertContains(response, 'value="bio"')
        self.assertContains(response, 'value="posts"')
        self.assertContains(response, 'data-column="view_percent"')
        self.assertContains(response, 'data-column="status"')
        self.assertContains(response, 'data-column="bio"')
