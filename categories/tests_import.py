"""Tests for the keyword Excel importer (stage 5)."""

import importlib
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from django.apps import apps as django_apps
from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import TestCase

from core.text import normalize_fa

from .keyword_import import (
    KeywordImportError,
    default_match_mode,
    import_keywords,
    read_workbook_structure,
)
from .models import Category, Keyword

XLSX = Path(settings.DATA_INPUT_DIR) / "keywords_organized.xlsx"


def xlsx_available() -> bool:
    return XLSX.is_file()


class WorkbookStructureTests(TestCase):
    def setUp(self):
        if not xlsx_available():
            self.skipTest("data_input/keywords_organized.xlsx موجود نیست")

    def test_real_sheets_and_columns(self):
        structure = read_workbook_structure(XLSX)
        self.assertEqual(
            structure["sheet_names"],
            [
                "دسته‌بندی کلمات",
                "فهرست کامل",
                "کلمات مشترک بین دسته‌ها",
                "راهنما",
            ],
        )
        full = next(
            item for item in structure["sheets"] if item["sheet"] == "فهرست کامل"
        )
        self.assertEqual(
            full["columns"],
            ["ردیف", "گروه", "دسته", "نوع", "کلیدواژه", "اسم", "بیو", "پیام"],
        )
        self.assertEqual(full["rows"], 570)


class KeywordImportTests(TestCase):
    def setUp(self):
        if not xlsx_available():
            self.skipTest("data_input/keywords_organized.xlsx موجود نیست")

    def test_import_creates_real_categories_and_keywords(self):
        report = import_keywords(XLSX)

        self.assertEqual(report.sheet, "فهرست کامل")
        self.assertEqual(report.rows, 570)
        self.assertEqual(report.categories_created, 20)
        self.assertEqual(report.created, 568)
        self.assertEqual(report.duplicates, 2)
        self.assertEqual(Category.objects.count(), 20)
        self.assertEqual(Keyword.objects.count(), 568)

    def test_second_import_rejects_all_rows_as_duplicates(self):
        import_keywords(XLSX)
        report = import_keywords(XLSX)

        self.assertEqual(report.created, 0)
        self.assertEqual(report.duplicates, 570)
        self.assertEqual(Keyword.objects.count(), 568)

    def test_default_match_mode_rule(self):
        self.assertEqual(default_match_mode("عطر"), Keyword.MatchMode.EXACT)
        self.assertEqual(default_match_mode("مد"), Keyword.MatchMode.EXACT)
        self.assertEqual(default_match_mode("آموزش"), Keyword.MatchMode.PREFIX)
        self.assertEqual(default_match_mode("آموزش آنلاین"), Keyword.MatchMode.PREFIX)

    def test_group_and_commercial_flags_are_imported(self):
        import_keywords(XLSX)

        commercial = Category.objects.get(name="فروشگاهی/تجاری")
        self.assertEqual(commercial.group, "تجاری و فروش")
        self.assertTrue(commercial.is_commercial)

        teacher = Category.objects.get(name="مدرس/آموزش‌دهنده")
        self.assertEqual(teacher.group, "★ دسته‌های کلیدی کارفرما")
        self.assertFalse(teacher.is_commercial)

        self.assertEqual(Category.objects.filter(is_commercial=True).count(), 7)
        self.assertEqual(
            set(
                Category.objects.filter(is_commercial=True).values_list(
                    "name", flat=True
                )
            ),
            {
                "خوراک و محصولات طبیعی",
                "زیبایی و آرایشی/بهداشتی",
                "صنایع دستی و دست‌ساز",
                "طلا و جواهر",
                "فروشگاهی/تجاری",
                "لوازم (خانه/تحریر/موبایل)",
                "پوشاک و مد",
            },
        )

    def test_reimport_backfills_group_on_an_existing_category(self):
        Category.objects.create(name="فروشگاهی/تجاری")

        import_keywords(XLSX)

        category = Category.objects.get(name="فروشگاهی/تجاری")
        self.assertEqual(category.group, "تجاری و فروش")
        self.assertTrue(category.is_commercial)

    def test_scores_follow_the_workbook_columns(self):
        import_keywords(XLSX)
        strong = Keyword.objects.get(phrase="آموزش آنلاین")
        weak = Keyword.objects.get(phrase="ارسال")
        penalty = Keyword.objects.get(
            phrase="آموزش و پرورش", category__name="مدرس/آموزش‌دهنده"
        )
        self.assertEqual(
            (strong.score_name, strong.score_bio, strong.score_posts),
            (6, 4, 2),
        )
        self.assertEqual(
            (weak.score_name, weak.score_bio, weak.score_posts),
            (3, 2, 1),
        )
        self.assertEqual(
            (penalty.score_name, penalty.score_bio, penalty.score_posts),
            (-6, -4, 0),
        )
        self.assertEqual(strong.phrase_norm, normalize_fa("آموزش آنلاین"))

    def test_all_penalty_keywords_have_zero_post_score(self):
        import_keywords(XLSX)
        penalties = Keyword.objects.filter(score_name__lt=0)
        self.assertTrue(penalties.exists())
        self.assertEqual(
            set(penalties.values_list("score_posts", flat=True)),
            {0},
        )

    def test_import_from_uploaded_file_object(self):
        with XLSX.open("rb") as handle:
            report = import_keywords(handle)
        self.assertEqual(report.created, 568)

    def test_unknown_sheet_raises_clear_error(self):
        with self.assertRaises(KeywordImportError) as caught:
            import_keywords(XLSX, sheet_name="شیت ناموجود")
        self.assertIn("شیت", str(caught.exception))


class MatchModeMigrationTests(TestCase):
    def test_contains_keywords_become_prefix_and_others_stay(self):
        migration = importlib.import_module(
            "categories.migrations.0005_categorizationsettings_posts_cap_and_more"
        )
        category = Category.objects.create(name="مهاجرت")
        contains = Keyword.objects.create(
            category=category, phrase="آموزش", match_mode=Keyword.MatchMode.CONTAINS
        )
        exact = Keyword.objects.create(
            category=category, phrase="عطر", match_mode=Keyword.MatchMode.EXACT
        )
        prefix = Keyword.objects.create(
            category=category, phrase="فروشگاه", match_mode=Keyword.MatchMode.PREFIX
        )

        out = StringIO()
        with redirect_stdout(out):
            migration.contains_to_prefix(django_apps, None)

        contains.refresh_from_db()
        exact.refresh_from_db()
        prefix.refresh_from_db()
        self.assertEqual(contains.match_mode, Keyword.MatchMode.PREFIX)
        self.assertEqual(exact.match_mode, Keyword.MatchMode.EXACT)
        self.assertEqual(prefix.match_mode, Keyword.MatchMode.PREFIX)
        self.assertIn("1 keywords converted", out.getvalue())


class KeywordCommandTests(TestCase):
    def setUp(self):
        if not xlsx_available():
            self.skipTest("data_input/keywords_organized.xlsx موجود نیست")

    def test_command_imports_keywords(self):
        out = StringIO()
        call_command("import_keywords", "keywords_organized.xlsx", stdout=out)
        text = out.getvalue()
        self.assertIn("568", text)
        self.assertIn("20", text)
        self.assertEqual(Keyword.objects.count(), 568)

    def test_missing_file_raises_command_error(self):
        with self.assertRaises(CommandError):
            call_command("import_keywords", "missing.xlsx", stdout=StringIO())

    def test_wrong_extension_raises_command_error(self):
        with self.assertRaises(CommandError):
            call_command("import_keywords", "sample_200.csv", stdout=StringIO())
