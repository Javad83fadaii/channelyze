"""Excel export of the keyword workspace.

The output uses the workbook's «فهرست کامل» column order plus the two
round-trip columns added in stage 6b: «حالت تطبیق» and «فعال».
"""

from __future__ import annotations

import tempfile

from django.http import FileResponse
from django.utils import timezone

from .models import Keyword
from .scoring import keyword_type_label

EXPORT_SHEET = "فهرست کامل"
EXPORT_HEADERS = [
    "ردیف",
    "گروه",
    "دسته",
    "نوع",
    "کلیدواژه",
    "اسم",
    "بیو",
    "پیام",
    "حالت تطبیق",
    "فعال",
]


def export_queryset():
    return (
        Keyword.objects.select_related("category")
        .order_by("category__group", "category__name", "phrase", "id")
    )


def iter_keyword_rows(queryset=None):
    queryset = queryset if queryset is not None else export_queryset()
    for index, keyword in enumerate(
        queryset.iterator(chunk_size=1000), start=1
    ):
        yield [
            index,
            keyword.category.group,
            keyword.category.name,
            keyword_type_label(
                keyword.score_name, keyword.score_bio, keyword.score_posts
            ),
            keyword.phrase,
            keyword.score_name,
            keyword.score_bio,
            keyword.score_posts,
            keyword.get_match_mode_display(),
            "بله" if keyword.is_active else "خیر",
        ]


def export_filename() -> str:
    today = timezone.localdate().strftime("%Y%m%d")
    return f"keywords-{today}.xlsx"


def excel_response(queryset=None):
    from openpyxl import Workbook

    workbook = Workbook(write_only=True)
    worksheet = workbook.create_sheet(EXPORT_SHEET)
    worksheet.append(EXPORT_HEADERS)
    for row in iter_keyword_rows(queryset):
        worksheet.append(row)

    handle = tempfile.TemporaryFile()
    workbook.save(handle)
    handle.seek(0)
    return FileResponse(
        handle,
        as_attachment=True,
        filename=export_filename(),
        content_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
    )
