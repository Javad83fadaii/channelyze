"""Streaming CSV and write-only Excel exports for the channel list."""

from __future__ import annotations

import csv
import io
import re
import tempfile

from django.http import FileResponse, StreamingHttpResponse
from django.utils import timezone

from .filters import categories_for_channels
from .models import Channel

EXPORT_HEADERS = [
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
]

# Fixed separator between category names in the «سایر دسته‌ها» column.
CATEGORY_SEPARATOR = "، "

_COLUMN_WIDTHS = {
    "A": 32,  # نام
    "B": 22,  # شناسه
    "C": 14,  # تعداد اعضا
    "D": 14,  # وضعیت
    "E": 14,  # درصد بازدید
    "F": 11,  # is_shop
    "G": 24,  # دسته اصلی
    "H": 42,  # سایر دسته‌ها
    "I": 12,  # نوع دسته
    "J": 17,  # امتیاز دسته اصلی
}

_STATUS_LABELS = dict(Channel.Status.choices)
_SOURCE_TYPE_LABELS = {"auto": "خودکار", "manual": "دستی"}

# Excel refuses control characters and cells longer than 32767 characters.
_ILLEGAL_CELL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MAX_CELL_LENGTH = 32767


def _clean(value):
    """Make a value safe for an Excel cell without changing numbers."""
    if isinstance(value, str):
        return _ILLEGAL_CELL_CHARS.sub("", value)[:_MAX_CELL_LENGTH]
    return value


def _main_category(categories: list[dict]) -> dict | None:
    """Return the rank-1 category, preferring the user's manual choice."""
    ranked = [item for item in categories if item.get("rank") == 1]
    if not ranked:
        return None
    return sorted(
        ranked,
        key=lambda item: (
            0 if item.get("source_type") == "manual" else 1,
            item.get("name") or "",
        ),
    )[0]


def _export_row(row: dict, categories: list[dict]) -> list:
    main = _main_category(categories)
    others = [
        item
        for item in categories
        if main is None or item.get("id") != main.get("id")
    ]
    return [
        _clean(row["name"] or row["channel_id"]),
        _clean(row["channel_id"]),
        row["members"] if row["members"] is not None else "",
        _clean(_STATUS_LABELS.get(row["status"], row["status"] or "")),
        (
            round(row["view_percent"], 2)
            if row["view_percent"] is not None
            else ""
        ),
        "بله" if row["is_shop"] else "خیر",
        _clean(main["name"]) if main else "",
        _clean(CATEGORY_SEPARATOR.join(item["name"] for item in others)),
        (
            _SOURCE_TYPE_LABELS.get(main.get("source_type"), "")
            if main
            else ""
        ),
        (
            round(main["score"], 2)
            if main and main.get("score") is not None
            else ""
        ),
    ]


def _expand_chunk(chunk: list[dict]):
    category_map = categories_for_channels(row["id"] for row in chunk)
    for row in chunk:
        yield _export_row(row, category_map.get(row["id"], []))


def iter_export_rows(queryset, chunk_size: int = 1000):
    """Yield export rows, loading categories once per chunk (no N+1)."""
    values = queryset.values(
        "id",
        "channel_id",
        "name",
        "members",
        "view_percent",
        "status",
        "is_shop",
    )
    chunk: list[dict] = []
    for row in values.iterator(chunk_size=chunk_size):
        chunk.append(row)
        if len(chunk) >= chunk_size:
            yield from _expand_chunk(chunk)
            chunk = []
    if chunk:
        yield from _expand_chunk(chunk)


def export_filename(extension: str) -> str:
    today = timezone.localdate().strftime("%Y%m%d")
    return f"channels-{today}.{extension}"


def csv_response(queryset):
    """UTF-8-SIG streaming CSV without building the result in memory."""

    def stream():
        yield "\ufeff"
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(EXPORT_HEADERS)
        yield buffer.getvalue()
        for row in iter_export_rows(queryset):
            buffer.seek(0)
            buffer.truncate(0)
            writer.writerow(row)
            yield buffer.getvalue()

    response = StreamingHttpResponse(
        stream(), content_type="text/csv; charset=utf-8"
    )
    response["Content-Disposition"] = (
        f'attachment; filename="{export_filename("csv")}"'
    )
    return response


def write_excel_workbook(queryset, handle, progress=None):
    """Write the styled workbook to an open binary handle.

    ``progress(done, total)`` is called periodically so a background job can
    expose a real progress bar without changing the export format.
    """
    total = queryset.count()
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    workbook = Workbook(write_only=True)
    # All plain cells use the first workbook font. Replacing it keeps the
    # export fast (no per-cell Font object for every text cell).
    workbook._fonts[0] = Font(name="Vazirmatn", size=11)
    worksheet = workbook.create_sheet("کانال‌ها")
    worksheet.sheet_view.rightToLeft = True
    worksheet.freeze_panes = "A2"
    for column, width in _COLUMN_WIDTHS.items():
        worksheet.column_dimensions[column].width = width

    header_font = Font(name="Vazirmatn", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Vazirmatn", size=11)
    header_fill = PatternFill("solid", fgColor="1F4E79")
    line = Side(style="thin", color="D6DEEA")
    border = Border(bottom=line)
    header_alignment = Alignment(
        horizontal="center", vertical="center", wrap_text=True
    )
    center_alignment = Alignment(horizontal="center", vertical="center")

    header_cells = []
    for title in EXPORT_HEADERS:
        cell = WriteOnlyCell(worksheet, value=title)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment
        cell.border = border
        header_cells.append(cell)
    worksheet.append(header_cells)
    worksheet.row_dimensions[1].height = 30

    # Columns with numeric formats: members, view percent, main score.
    numeric_columns = {
        2: "#,##0",
        4: "0.00",
        9: "0.00",
    }
    last_row = 1
    for row_index, values in enumerate(iter_export_rows(queryset), start=2):
        cells = []
        for column, value in enumerate(values):
            if column in numeric_columns:
                cell = WriteOnlyCell(worksheet, value=value)
                cell.font = body_font
                cell.number_format = numeric_columns[column]
                cell.alignment = center_alignment
                cells.append(cell)
            else:
                cells.append(value)
        worksheet.append(cells)
        last_row = row_index
        if progress and row_index % 250 == 0:
            progress(min(row_index - 1, total), total)

    worksheet.auto_filter.ref = f"A1:J{last_row}"

    if progress:
        progress(total, total)
    workbook.save(handle)
    return last_row


def excel_response(queryset):
    """Write-only, RTL styled workbook saved to a temporary file and served."""
    handle = tempfile.TemporaryFile()
    write_excel_workbook(queryset, handle)
    handle.seek(0)
    return FileResponse(
        handle,
        as_attachment=True,
        filename=export_filename("xlsx"),
        content_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
    )
