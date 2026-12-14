"""Import keywords from an Excel workbook (and optionally CSV via the wizard).

Examples::

    python manage.py import_keywords keywords_organized.xlsx
    python manage.py import_keywords keywords_organized.xlsx --sheet "فهرست کامل"
    python manage.py import_keywords keywords_organized.xlsx --mapping "قالب من"
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from categories.keyword_import import KeywordImportError
from categories.models import Keyword
from importer.command_utils import load_mapping_option
from importer.field_specs import DATA_KEYWORDS
from importer.keyword_service import import_keywords_table


class Command(BaseCommand):
    help = "ایمپورت کلیدواژه‌ها از فایل اکسل (شیت فهرست کامل)"

    def add_arguments(self, parser):
        parser.add_argument("path", help="مسیر فایل xlsx (مطلق یا داخل data_input)")
        parser.add_argument("--sheet", default="", help="نام شیت؛ پیش‌فرض: خودکار")
        parser.add_argument(
            "--mapping",
            default="",
            help="نام قالب نگاشت یا مسیر فایل JSON نگاشت",
        )
        parser.add_argument(
            "--mode",
            choices=["add", "replace"],
            default="add",
            help="add: فقط افزودن (پیش‌فرض)، replace: جایگزینی همه کلیدواژه‌ها",
        )

    def handle(self, *args, **options):
        raw = Path(options["path"]).expanduser()
        candidates = [raw]
        if not raw.is_absolute():
            candidates.append(Path(settings.DATA_INPUT_DIR) / raw)
        path = next((item for item in candidates if item.is_file()), None)
        if path is None:
            raise CommandError(f"فایل پیدا نشد: {options['path']}")
        if path.suffix.lower() not in {".xlsx", ".xlsm"}:
            raise CommandError("فقط فایل اکسل xlsx/xlsm قابل ایمپورت است.")

        source = {"sheet": options.get("sheet") or ""}
        before = Keyword.objects.count()
        try:
            mapping = load_mapping_option(
                options.get("mapping") or "",
                DATA_KEYWORDS,
                path,
                source,
            )
            report = import_keywords_table(
                path,
                mode=options.get("mode") or "add",
                mapping=mapping,
                source=source,
            )
        except (KeywordImportError, CommandError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(f"ایمپورت کلیدواژه‌ها — {path.name} (شیت: {report.sheet})")
        self.stdout.write(f"  ردیف‌های خوانده‌شده : {report.rows}")
        self.stdout.write(f"  دسته‌های جدید     : {report.categories_created}")
        self.stdout.write(
            f"  کلیدواژه‌های جدید  : {report.created} "
            f"(کل {before} → {Keyword.objects.count()})"
        )
        self.stdout.write(f"  تکراری‌ها          : {report.duplicates}")
        self.stdout.write(f"  ردیف‌های نامعتبر   : {report.invalid}")
        if report.deleted:
            self.stdout.write(f"  حذف‌شده‌ها          : {report.deleted}")
        stamp = timezone.localtime().strftime("%Y%m%d_%H%M%S")
        self.stdout.write(f"  زمان              : {stamp}")
