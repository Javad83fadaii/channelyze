"""Show random rows of sample_200.csv with their normalized text."""

import csv
import random
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.text import normalize_fa

SAMPLE_FILE = "sample_200.csv"
POST_TEXT_FIELDS = (
    "پست آخر 1 متن",
    "پست آخر 2 متن",
    "پست آخر 3 متن",
    "پست قبل ۲۴ ساعت 1 متن",
    "پست قبل ۲۴ ساعت 2 متن",
    "پست قبل ۲۴ ساعت 3 متن",
)


def _first_post_text(row: dict) -> str:
    for field in POST_TEXT_FIELDS:
        value = (row.get(field) or "").strip()
        if value:
            return value
    return ""


def _short(value: str, limit: int = 160) -> str:
    one_line = " ".join((value or "").split())
    return one_line if len(one_line) <= limit else one_line[:limit] + "…"


class Command(BaseCommand):
    help = "نمایش چند ردیف تصادفی نمونه CSV همراه با متن اصلی و نرمال‌شده"

    def add_arguments(self, parser):
        parser.add_argument("--rows", type=int, default=10, help="تعداد ردیف (پیش‌فرض: ۱۰)")
        parser.add_argument("--seed", type=int, default=None, help="عدد تصادفی برای تکرارپذیری")

    def handle(self, *args, **options):
        path = Path(settings.DATA_INPUT_DIR) / SAMPLE_FILE
        if not path.exists():
            raise CommandError(f"فایل نمونه پیدا نشد: {path}")

        with path.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        if not rows:
            raise CommandError("فایل نمونه خالی است.")

        count = max(1, min(options["rows"], len(rows)))
        rng = random.Random(options["seed"])
        chosen = rng.sample(rows, count)

        self.stdout.write(f"نمونه {count} ردیف تصادفی از {path.name}\n")
        for index, row in enumerate(chosen, 1):
            self.stdout.write(f"[{index}] {row.get('شناسه کانال', '')}")
            self._show("نام", row.get("نام کانال") or "")
            self._show("بیو", row.get("بیو") or "")
            self._show("پست", _first_post_text(row))
            self.stdout.write("")

    def _show(self, label: str, value: str) -> None:
        if not value.strip():
            return
        self.stdout.write(f"  {label:<4} | اصل   : {_short(value)}")
        self.stdout.write(f"  {'':<4} | نرمال : {_short(normalize_fa(value))}")
