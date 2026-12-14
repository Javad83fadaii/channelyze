"""Extract admin handles from channel bios and posts."""

from django.core.management.base import BaseCommand

from channels.admin_extraction import extract_admins


class Command(BaseCommand):
    help = "استخراج آیدی ادمین‌ها از بیوی کانال‌ها (و در صورت نیاز پست‌ها)"

    def add_arguments(self, parser):
        parser.add_argument(
            "--scan-posts",
            action="store_true",
            help="متن پست‌ها را هم اسکن کن (پیش‌فرض: فقط بیو)",
        )

    def handle(self, *args, **options):
        report = extract_admins(scan_posts=options["scan_posts"])
        self.stdout.write("استخراج ادمین‌ها انجام شد")
        self.stdout.write(f"  کانال اسکن‌شده    : {report.channels_scanned}")
        self.stdout.write(f"  بیوی بررسی‌شده    : {report.bios_scanned}")
        self.stdout.write(f"  پست بررسی‌شده     : {report.posts_scanned}")
        self.stdout.write(f"  کاندید یکتا       : {report.candidates}")
        self.stdout.write(f"  ادمین جدید        : {report.admins_created}")
        self.stdout.write(f"  رابطه جدید        : {report.relations_created}")
        self.stdout.write(f"  رابطه به‌روزشده    : {report.relations_updated}")
        self.stdout.write(f"  حفظ‌شده (دستی)     : {report.preserved}")
        self.stdout.write(f"  ردشده (نادیده)     : {report.skipped_rejected}")
        self.stdout.write(f"  مسدودشده          : {report.blocked}")
        self.stdout.write(f"  ربات              : {report.bots}")
        self.stdout.write(f"  پلتفرم‌ها          : {dict(report.by_platform)}")
        self.stdout.write(f"  اطمینان            : {dict(report.by_confidence)}")
        self.stdout.write(f"  زمان              : {report.elapsed:.2f} ثانیه")
