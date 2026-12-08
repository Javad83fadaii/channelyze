"""Unified, streaming readers for CSV/TSV/TXT and Excel workbooks.

The rest of the importer never talks to ``csv`` or ``openpyxl`` directly.  A
reader turns any supported file into:

* a list of header names,
* an iterator of ``(original_row_number, values)`` pairs.

CSV files are streamed line by line; XLSX/XLSM files use openpyxl in
``read_only`` mode so a large workbook is never loaded into memory as a whole.
The layer is deliberately independent from the mapping and writer layers, so a
new source (for example a web API) can be added later without touching them.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Iterator

CSV_EXTENSIONS = {".csv", ".tsv", ".txt"}
EXCEL_EXTENSIONS = {".xlsx", ".xlsm"}
LEGACY_EXCEL_EXTENSIONS = {".xls"}
SUPPORTED_EXTENSIONS = CSV_EXTENSIONS | EXCEL_EXTENSIONS
ALL_EXTENSIONS = SUPPORTED_EXTENSIONS | LEGACY_EXCEL_EXTENSIONS

ENCODINGS = ("utf-8-sig", "utf-8", "cp1256", "utf-16")
DELIMITERS = (",", ";", "\t")
DELIMITER_LABELS = {",": "کاما (,)", ";": "نقطه‌ویرگول (;)", "\t": "تب"}

FIELD_SIZE_LIMIT = 100_000_000
PREVIEW_ROWS = 10
SAMPLE_BYTES = 64 * 1024


class ReaderError(Exception):
    """A clear Persian error about the file, its encoding or its structure."""


@dataclass
class TableInfo:
    path: Path
    kind: str  # "csv" or "xlsx"
    encoding: str = ""
    delimiter: str = ""
    sheet: str = ""
    sheet_names: list[str] = field(default_factory=list)
    header_row: int = 1
    headers: list[str] = field(default_factory=list)
    preview: list[tuple[int, list]] = field(default_factory=list)
    total_rows: int | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def is_excel(self) -> bool:
        return self.kind == "xlsx"

    def to_source(self) -> dict:
        return {
            "kind": self.kind,
            "encoding": self.encoding,
            "delimiter": self.delimiter,
            "sheet": self.sheet,
            "header_row": self.header_row,
        }


def is_supported(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_EXTENSIONS


def kind_for(path: str | Path) -> str:
    suffix = Path(path).suffix.lower()
    if suffix in EXCEL_EXTENSIONS:
        return "xlsx"
    if suffix in LEGACY_EXCEL_EXTENSIONS:
        raise ReaderError(
            "فایل‌های xls قدیمی پشتیبانی نمی‌شوند؛ ابتدا در Excel آن را با پسوند xlsx ذخیره کنید."
        )
    if suffix in CSV_EXTENSIONS:
        return "csv"
    raise ReaderError(
        "پسوند فایل پشتیبانی نمی‌شود. فایل‌های csv، tsv، txt، xlsx و xlsm مجاز هستند."
    )


# --- CSV --------------------------------------------------------------------


def detect_encoding(path: str | Path) -> str:
    """Return the first encoding that decodes the beginning of the file."""
    with Path(path).open("rb") as handle:
        raw = handle.read(SAMPLE_BYTES)
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return "utf-16"
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    for encoding in ("utf-8", "cp1256"):
        try:
            raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        return encoding
    return "cp1256"


def detect_delimiter(sample_text: str) -> str:
    """Guess comma, semicolon or tab from the first logical line."""
    sample = "\n".join(sample_text.splitlines()[:5])
    if not sample.strip():
        return ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        if dialect.delimiter in {",", ";", "\t", "|"}:
            return "\t" if dialect.delimiter == "|" else dialect.delimiter
    except csv.Error:
        pass
    counts = {delimiter: sample.count(delimiter) for delimiter in DELIMITERS}
    best = max(counts, key=counts.get)
    return best if counts[best] else ","


def _open_text(path: Path, encoding: str):
    try:
        return path.open("r", encoding=encoding, newline="")
    except LookupError as exc:
        raise ReaderError(f"انکودینگ «{encoding}» شناخته‌شده نیست.") from exc
    except OSError as exc:
        raise ReaderError(f"فایل باز نشد: {exc}") from exc


def _csv_rows(path: Path, encoding: str, delimiter: str, header_row: int):
    """Yield ``(row_number, values)`` for a CSV file, streaming only."""
    try:
        csv.field_size_limit(FIELD_SIZE_LIMIT)
    except OverflowError:
        csv.field_size_limit(2_000_000_000)
    handle = _open_text(path, encoding)
    try:
        reader = csv.reader(handle, delimiter=delimiter)
        header: list[str] | None = None
        logical = 0
        for values in reader:
            logical += 1
            if logical < header_row:
                continue
            if header is None:
                header = [str(value).strip() for value in values]
                yield ("header", header)  # type: ignore[misc]
                continue
            yield (logical, values)
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ReaderError(f"خطا در خواندن فایل CSV: {exc}") from exc
    finally:
        handle.close()


def _describe_csv(path: Path, encoding: str, delimiter: str, header_row: int) -> TableInfo:
    headers: list[str] = []
    preview: list[tuple[int, list]] = []
    rows = _csv_rows(path, encoding, delimiter, header_row)
    try:
        for marker, values in rows:
            if marker == "header":
                headers = list(values)
                continue
            preview.append((int(marker), list(values)))
            if len(preview) >= PREVIEW_ROWS:
                break
    except StopIteration:
        pass
    finally:
        rows.close()
    if not headers:
        raise ReaderError("فایل خالی است یا ردیف عنوان پیدا نشد.")
    if not any(name.strip() for name in headers):
        raise ReaderError("ردیف عنوان خالی است؛ ردیف عنوان دیگری انتخاب کنید.")
    return TableInfo(
        path=path,
        kind="csv",
        encoding=encoding,
        delimiter=delimiter,
        header_row=header_row,
        headers=headers,
        preview=preview,
    )


# --- XLSX -------------------------------------------------------------------


def _open_workbook(path: Path):
    from openpyxl import load_workbook

    try:
        return load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises several unrelated types
        raise ReaderError(f"فایل اکسل قابل خواندن نیست: {exc}") from exc


def _row_values(values) -> list:
    return list(values) if values is not None else []


def _header_cells(values) -> list[str]:
    result = []
    for value in values:
        if value is None:
            result.append("")
        else:
            result.append(str(value).strip())
    return result


def list_sheets(path: str | Path) -> list[str]:
    workbook = _open_workbook(Path(path))
    try:
        return list(workbook.sheetnames)
    finally:
        workbook.close()


def suggest_sheet(path: str | Path, expected_headers: Iterable[str] = ()) -> str:
    """Pick the sheet whose first rows resemble the expected header names."""
    workbook = _open_workbook(Path(path))
    try:
        wanted = {_normalize_header(value) for value in expected_headers if value}
        best_name = workbook.sheetnames[0] if workbook.sheetnames else ""
        best_score = -1
        for worksheet in workbook.worksheets:
            score = 0
            rows = worksheet.iter_rows(min_row=1, max_row=6, values_only=True)
            for values in rows:
                names = [_normalize_header(cell) for cell in _header_cells(values)]
                if not any(names):
                    continue
                if wanted:
                    hits = sum(1 for name in names if name in wanted)
                    score = max(score, hits)
                else:
                    score = max(score, sum(1 for name in names if name))
            if score > best_score:
                best_score = score
                best_name = worksheet.title
        return best_name
    finally:
        workbook.close()


def _xlsx_rows(path: Path, sheet: str, header_row: int):
    workbook = _open_workbook(path)
    try:
        if sheet and sheet not in workbook.sheetnames:
            raise ReaderError(f"شیت «{sheet}» در فایل اکسل نیست.")
        worksheet = workbook[sheet] if sheet else workbook.worksheets[0]
        header: list[str] | None = None
        for number, values in enumerate(
            worksheet.iter_rows(values_only=True), start=1
        ):
            if number < header_row:
                continue
            if header is None:
                header = _header_cells(values)
                yield ("header", header)  # type: ignore[misc]
                continue
            yield (number, _row_values(values))
    except ReaderError:
        raise
    except Exception as exc:  # openpyxl can raise on corrupt rows
        raise ReaderError(f"خطا در خواندن شیت اکسل: {exc}") from exc
    finally:
        workbook.close()


def _describe_xlsx(path: Path, sheet: str, header_row: int) -> TableInfo:
    workbook = _open_workbook(path)
    try:
        names = list(workbook.sheetnames)
        if not names:
            raise ReaderError("فایل اکسل هیچ شیتی ندارد.")
        if not sheet:
            sheet = names[0]
        if sheet not in names:
            raise ReaderError(f"شیت «{sheet}» در فایل اکسل نیست.")
        worksheet = workbook[sheet]
        total = worksheet.max_row
    finally:
        workbook.close()

    headers: list[str] = []
    preview: list[tuple[int, list]] = []
    rows = _xlsx_rows(path, sheet, header_row)
    try:
        for marker, values in rows:
            if marker == "header":
                headers = list(values)
                continue
            preview.append((int(marker), list(values)))
            if len(preview) >= PREVIEW_ROWS:
                break
    finally:
        rows.close()
    if not headers:
        raise ReaderError("شیت خالی است یا ردیف عنوان پیدا نشد.")
    if not any(name.strip() for name in headers):
        raise ReaderError("ردیف عنوان خالی است؛ ردیف عنوان دیگری انتخاب کنید.")
    return TableInfo(
        path=path,
        kind="xlsx",
        sheet=sheet,
        sheet_names=names,
        header_row=header_row,
        headers=headers,
        preview=preview,
        total_rows=max(0, (total or 0) - header_row) if total else None,
    )


# --- Public API -------------------------------------------------------------


def describe(
    path: str | Path,
    *,
    encoding: str = "",
    delimiter: str = "",
    sheet: str = "",
    header_row: int = 1,
    expected_headers: Iterable[str] = (),
) -> TableInfo:
    """Read the structure of a file without consuming all its rows."""
    path = Path(path)
    if not path.is_file():
        raise ReaderError(f"فایل پیدا نشد: {path}")
    kind = kind_for(path)
    try:
        header_row = max(1, int(header_row or 1))
    except (TypeError, ValueError):
        header_row = 1

    if kind == "csv":
        encoding = encoding or detect_encoding(path)
        if encoding not in ENCODINGS:
            raise ReaderError(f"انکودینگ «{encoding}» پشتیبانی نمی‌شود.")
        if not delimiter:
            sample = _read_sample(path, encoding)
            delimiter = detect_delimiter(sample)
        if delimiter not in {",", ";", "\t"}:
            raise ReaderError("جداکننده باید کاما، نقطه‌ویرگول یا تب باشد.")
        return _describe_csv(path, encoding, delimiter, header_row)

    if not sheet:
        sheet = suggest_sheet(path, expected_headers)
    return _describe_xlsx(path, sheet, header_row)


def _read_sample(path: Path, encoding: str) -> str:
    handle = _open_text(path, encoding)
    try:
        return handle.read(SAMPLE_BYTES)
    finally:
        handle.close()


def iter_rows(
    path: str | Path,
    *,
    encoding: str = "",
    delimiter: str = "",
    sheet: str = "",
    header_row: int = 1,
) -> Iterator[tuple[int, list]]:
    """Stream ``(row_number, values)``. The header row is skipped."""
    path = Path(path)
    kind = kind_for(path)
    if kind == "csv":
        encoding = encoding or detect_encoding(path)
        if not delimiter:
            delimiter = detect_delimiter(_read_sample(path, encoding))
        rows = _csv_rows(path, encoding, delimiter, max(1, int(header_row or 1)))
    else:
        rows = _xlsx_rows(path, sheet, max(1, int(header_row or 1)))
    for marker, values in rows:
        if marker == "header":
            continue
        yield int(marker), list(values)
    rows.close()


def headers_of(info: TableInfo) -> list[str]:
    return list(info.headers)


def _normalize_header(value) -> str:
    from core.text import normalize_fa

    text = normalize_fa(str(value or ""))
    for char in ("_", "-", "‌"):
        text = text.replace(char, " ")
    return " ".join(text.split())
