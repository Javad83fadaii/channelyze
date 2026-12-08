"""Import a channel CSV from the command line.

Examples::

    python manage.py import_channels sample_200.csv --dry-run
    python manage.py import_channels data_input/sample_200.csv
    python manage.py import_channels sample_200.csv --mode replace
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from importer.command_utils import load_mapping_option
from importer.field_specs import DATA_CHANNELS
from importer.services import (
    ImportBusyError,
    ImportValidationError,
    import_channels,
)


class Command(BaseCommand):
    help = "ایمپورت فایل CSV کانال‌ها (حالت upsert یا replace)"

    def add_arguments(self, parser):
        parser.add_argument("path", help="مسیر فایل CSV (مطلق یا داخل data_input)")
        parser.add_argument(
            "--mode",
            choices=["upsert", "replace"],
            default="upsert",
            help="upsert: افزودن/آپدیت (پیش‌فرض)، replace: حذف همه و ایمپورت مجدد",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="فقط پیش‌نمایش؛ هیچ چیزی در دیتابیس نوشته نمی‌شود",
        )
        parser.add_argument(
            "--sheet",
            default="",
            help="نام شیت اکسل (برای xlsx/xlsm)؛ پیش‌فرض: خودکار",
        )
        parser.add_argument(
            "--mapping",
            default="",
            help="نام قالب نگاشت یا مسیر فایل JSON نگاشت",
        )

    def handle(self, *args, **options):
        path = self._resolve(options["path"])
        source = {"sheet": options.get("sheet") or ""}
        try:
            mapping = load_mapping_option(
                options.get("mapping") or "",
                DATA_CHANNELS,
                path,
                source,
            )
            report = import_channels(
                path,
                mode=options["mode"],
                dry_run=options["dry_run"],
                mapping=mapping,
                source=source,
            )
        except (ImportValidationError, ImportBusyError) as exc:
            raise CommandError(str(exc)) from exc

        prefix = "پیش‌نمایش" if report.dry_run else "ایمپورت"
        self.stdout.write(f"{prefix} {path.name} — حالت {report.mode}")
        self.stdout.write(f"  کل ردیف‌ها        : {report.total_rows}")
        self.stdout.write(f"  کانال جدید       : {report.created}")
        self.stdout.write(f"  کانال آپدیت‌شده   : {report.updated}")
        self.stdout.write(f"  قدیمی‌تر (ردشده)  : {report.skipped_older}")
        self.stdout.write(f"  ردیف خراب (ردشده) : {report.rejected}")
        self.stdout.write(f"  پست نوشته‌شده     : {report.posts_created}")
        self.stdout.write(f"  وضعیت ناشناخته    : {report.unknown_status}")
        self.stdout.write(f"  فورواردی ناشناخته : {report.unknown_forward}")
        self.stdout.write(f"  توزیع وضعیت‌ها    : {dict(report.status_counts)}")
        self.stdout.write(f"  زمان              : {report.elapsed:.2f} ثانیه")

        if report.database_backup:
            self.stdout.write(f"  پشتیبان دیتابیس   : {report.database_backup}")
        if report.manual_total:
            self.stdout.write(
                f"  دسته‌های دستی     : {report.manual_total} "
                f"(برگردانده: {report.manual_restored}، گم‌شده: {report.manual_missing})"
            )
        if report.errors_file:
            self.stdout.write(f"  فایل خطاها        : {report.errors_file}")

        if report.rejected_samples:
            self.stdout.write("\nنمونه ردیف‌های ردشده:")
            for sample in report.rejected_samples[:10]:
                self.stdout.write(
                    f"  سطر {sample['row']} | {sample['channel_id'] or '-'} | {sample['reason']}"
                )

    @staticmethod
    def _resolve(raw: str) -> Path:
        path = Path(raw).expanduser()
        candidates = [path]
        if not path.is_absolute():
            candidates.append(Path(settings.DATA_INPUT_DIR) / path)
        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve()
        raise CommandError(f"فایل پیدا نشد: {raw}")
