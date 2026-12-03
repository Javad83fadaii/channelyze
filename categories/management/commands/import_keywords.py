"""Import keywords from keywords_organized.xlsx."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from categories.keyword_import import KeywordImportError, import_keywords
from categories.models import Keyword


class Command(BaseCommand):
    help = "ایمپورت کلیدواژهها از فایل اکسل (شیت فهرست کامل)"

    def add_arguments(self, parser):
        parser.add_argument("path", help="مسیر فایل xlsx (مطلق یا داخل data_input)")
        parser.add_argument("--sheet", default="", help="نام شیت؛ پیشفرض: فهرست کامل")

    def handle(self, *args, **options):
        from pathlib import Path

        raw = Path(options["path"]).expanduser()
        candidates = [raw]
        if not raw.is_absolute():
            candidates.append(Path(settings.DATA_INPUT_DIR) / raw)
        path = next((item for item in candidates if item.is_file()), None)
        if path is None:
            raise CommandError(f"فایل پیدا نشد: {options['path']}")
        if path.suffix.lower() not in {".xlsx", ".xlsm"}:
            raise CommandError("فقط فایل اکسل xlsx/xlsm قابل ایمپورت است.")

        before = Keyword.objects.count()
        try:
            report = import_keywords(path, sheet_name=options["sheet"])
        except KeywordImportError as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(f"ایمپورت کلیدواژهها — {path.name} (شیت: {report.sheet})")
        self.stdout.write(f"  ردیفهای خواندهشده : {report.rows}")
        self.stdout.write(f"  دستههای جدید     : {report.categories_created}")
        self.stdout.write(f"  کلیدواژههای جدید  : {report.created} (کل {before} → {Keyword.objects.count()})")
        self.stdout.write(f"  تکراریها          : {report.duplicates}")
        self.stdout.write(f"  ردیفهای نامعتبر   : {report.invalid}")
        stamp = timezone.localtime().strftime("%Y%m%d_%H%M%S")
        self.stdout.write(f"  زمان              : {stamp}")
