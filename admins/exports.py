"""CSV and Excel exports for the filtered admin list."""

from __future__ import annotations

import csv
import io
import tempfile

from django.http import FileResponse, StreamingHttpResponse
from django.utils import timezone

from channels.exports import _clean
from channels.filters import categories_for_channels
from channels.models import ChannelAdmin

from .filters import _visible_links, filtered_admins

EXPORT_HEADERS = [
    "آیدی",
    "پلتفرم",
    "وضعیت",
    "تعداد کانال",
    "دسته‌ها",
    "دسته‌های اصلی",
    "شناسه کانال‌ها",
]

CATEGORY_SEPARATOR = "، "
CHANNEL_SEPARATOR = "، "


def export_filename(extension: str) -> str:
    today = timezone.localdate().strftime("%Y%m%d")
    return f"admins-{today}.{extension}"


def _admin_links(admin_ids: list[int], filters) -> dict[int, list]:
    result: dict[int, list] = {}
    for link in (
        _visible_links(filters)
        .filter(admin_id__in=admin_ids)
        .select_related("channel")
        .order_by("channel__channel_id")
    ):
        result.setdefault(link.admin_id, []).append(link)
    return result


def iter_export_rows(queryset, filters, chunk_size: int = 500):
    chunk: list = []
    for admin in queryset.iterator(chunk_size=chunk_size):
        chunk.append(admin)
        if len(chunk) >= chunk_size:
            yield from _expand_chunk(chunk, filters)
            chunk = []
    if chunk:
        yield from _expand_chunk(chunk, filters)


def _expand_chunk(chunk: list, filters):
    links = _admin_links([admin.pk for admin in chunk], filters)
    channel_ids = [
        link.channel_id for items in links.values() for link in items
    ]
    category_map = categories_for_channels(channel_ids)
    for admin in chunk:
        admin_links = links.get(admin.pk, [])
        category_names = sorted(
            {
                item["name"]
                for link in admin_links
                for item in category_map.get(link.channel_id, [])
            }
        )
        main_names = sorted(
            {
                item["name"]
                for link in admin_links
                for item in category_map.get(link.channel_id, [])
                if item.get("is_main")
            }
        )
        yield [
            _clean(admin.handle),
            _clean(admin.get_platform_display()),
            _clean(admin.get_status_display()),
            len(admin_links),
            _clean(CATEGORY_SEPARATOR.join(category_names)),
            _clean(CATEGORY_SEPARATOR.join(main_names)),
            _clean(CHANNEL_SEPARATOR.join(link.channel.channel_id for link in admin_links)),
        ]


def csv_response(filters):
    queryset = filtered_admins(filters)

    def stream():
        yield "\ufeff"
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(EXPORT_HEADERS)
        yield buffer.getvalue()
        for row in iter_export_rows(queryset, filters):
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


def write_excel_workbook(filters, handle):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    queryset = filtered_admins(filters)
    workbook = Workbook(write_only=True)
    workbook._fonts[0] = Font(name="Vazirmatn", size=11)
    worksheet = workbook.create_sheet("ادمین‌ها")
    worksheet.sheet_view.rightToLeft = True
    worksheet.freeze_panes = "A2"
    widths = {
        "A": 28,
        "B": 14,
        "C": 14,
        "D": 12,
        "E": 44,
        "F": 44,
        "G": 60,
    }
    for column, width in widths.items():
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

    last_row = 1
    for row_index, values in enumerate(iter_export_rows(queryset, filters), start=2):
        cells = []
        for column, value in enumerate(values):
            if column == 3:
                cell = WriteOnlyCell(worksheet, value=value)
                cell.font = body_font
                cell.number_format = "#,##0"
                cell.alignment = center_alignment
                cells.append(cell)
            else:
                cells.append(value)
        worksheet.append(cells)
        last_row = row_index
    worksheet.auto_filter.ref = f"A1:G{last_row}"
    workbook.save(handle)
    return last_row


def excel_response(filters):
    handle = tempfile.TemporaryFile()
    write_excel_workbook(filters, handle)
    handle.seek(0)
    return FileResponse(
        handle,
        as_attachment=True,
        filename=export_filename("xlsx"),
        content_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
    )
