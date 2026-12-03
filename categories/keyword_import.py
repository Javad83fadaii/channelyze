"""Import keywords from the real ``keywords_organized.xlsx`` workbook.

The workbook is read with openpyxl in read-only mode. Its main sheet is
``فهرست کامل`` with columns: ردیف، گروه، دسته، نوع، کلیدواژه، اسم، بیو، پیام.
The three score columns are copied into ``Keyword.score_name``,
``Keyword.score_bio`` and ``Keyword.score_posts`` exactly as the workbook
defines them (strong 6/4/2, weak 3/2/1, penalty -6/-4/0). The ``گروه`` column
is copied into ``Category.group``; categories in the commercial group are
marked as ``is_commercial``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from openpyxl import load_workbook

from core.text import normalize_fa

from .models import COMMERCIAL_GROUP, Category, Keyword
from .scoring import TYPE_SCORES
from .versions import bump_keywords_version, suspend_version_bumps

FULL_SHEET = "فهرست کامل"
GROUP_HEADER = "گروه"
CATEGORY_HEADER = "دسته"
PHRASE_HEADER = "کلیدواژه"
TYPE_HEADER = "نوع"
NAME_SCORE_HEADER = "اسم"
BIO_SCORE_HEADER = "بیو"
POSTS_SCORE_HEADER = "پیام"
MATCH_MODE_HEADER = "حالت تطبیق"
ACTIVE_HEADER = "فعال"


class KeywordImportError(Exception):
    """Clear Persian error about the workbook or its header."""


@dataclass
class KeywordImportReport:
    path: str
    sheet: str = ""
    mode: str = "add"
    rows: int = 0
    categories_created: int = 0
    created: int = 0
    duplicates: int = 0
    unchanged: int = 0
    score_differences: int = 0
    invalid: int = 0
    deleted: int = 0
    backup_path: str = ""
    samples: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "sheet": self.sheet,
            "mode": self.mode,
            "rows": self.rows,
            "categories_created": self.categories_created,
            "created": self.created,
            "duplicates": self.duplicates,
            "unchanged": self.unchanged,
            "score_differences": self.score_differences,
            "invalid": self.invalid,
            "deleted": self.deleted,
            "backup_path": self.backup_path,
            "samples": self.samples,
        }


def default_match_mode(phrase: str) -> str:
    """Short single words are exact; everything else starts at a token."""
    normalized = normalize_fa(phrase)
    if normalized and " " not in normalized and len(normalized) <= 3:
        return Keyword.MatchMode.EXACT
    return Keyword.MatchMode.PREFIX


def import_keywords(
    source, *, sheet_name: str = "", replace: bool = False
) -> KeywordImportReport:
    """Import keywords from a path or an uploaded file object.

    ``replace=False`` only adds new category/phrase pairs and leaves every
    existing keyword untouched. ``replace=True`` deletes all keywords (but not
    categories or ChannelCategory rows) after the caller has taken a backup.
    """
    report = KeywordImportReport(
        path=getattr(source, "name", str(source)),
        mode="replace" if replace else "add",
    )
    workbook = None
    try:
        try:
            workbook = load_workbook(source, read_only=True, data_only=True)
        except Exception as exc:  # openpyxl raises several exception types
            raise KeywordImportError(f"فایل اکسل قابل خواندن نیست: {exc}") from exc

        worksheet = _select_sheet(workbook, sheet_name)
        report.sheet = worksheet.title
        rows = worksheet.iter_rows(values_only=True)
        try:
            header = next(rows)
        except StopIteration:
            raise KeywordImportError("فایل اکسل خالی است یا سطر هدر ندارد.") from None
        indexes = _header_indexes(header)
        categories: dict[str, Category] = {
            category.name: category for category in Category.objects.all()
        }

        if replace:
            # Categories and ChannelCategory rows are intentionally preserved.
            with suspend_version_bumps():
                deleted, _details = Keyword.objects.all().delete()
            report.deleted = deleted
            existing_scores: dict[tuple[int, str], tuple[float, float, float]] = {}
        else:
            existing_scores = {
                (category_id, phrase_norm): (
                    float(name or 0),
                    float(bio or 0),
                    float(posts or 0),
                )
                for category_id, phrase_norm, name, bio, posts in Keyword.objects.values_list(
                    "category_id",
                    "phrase_norm",
                    "score_name",
                    "score_bio",
                    "score_posts",
                )
            }

        pending: list[Keyword] = []

        for row in rows:
            if not any(value is not None and str(value).strip() for value in row):
                continue
            report.rows += 1
            try:
                group = _cell(row, indexes.get(GROUP_HEADER, -1)).strip()
                category_name = _cell(row, indexes[CATEGORY_HEADER]).strip()
                phrase = _cell(row, indexes[PHRASE_HEADER]).strip()
                if not category_name or not phrase:
                    raise KeywordImportError("دسته یا کلیدواژه خالی است.")
                score_name, score_bio, score_posts = _scores(row, indexes)
            except KeywordImportError as exc:
                report.invalid += 1
                _sample(report, row, indexes, str(exc))
                continue

            category_key = category_name[:120]
            category = categories.get(category_key)
            if category is None:
                category = Category.objects.create(
                    name=category_key,
                    group=group[:120],
                    is_commercial=group == COMMERCIAL_GROUP,
                )
                categories[category_key] = category
                report.categories_created += 1
            elif group and not category.group:
                # Add-only imports never rewrite an existing category. The one
                # exception is a blank group from an older database: fill it
                # once so the workspace can group the category correctly.
                category.group = group[:120]
                category.is_commercial = group == COMMERCIAL_GROUP
                category.save(update_fields=["group", "is_commercial"])

            phrase_norm = normalize_fa(phrase)
            key = (category.pk, phrase_norm)
            scores = (score_name, score_bio, score_posts)
            if key in existing_scores:
                report.duplicates += 1
                if _same_scores(existing_scores[key], scores):
                    report.unchanged += 1
                else:
                    report.score_differences += 1
                _sample(report, row, indexes, "تکراری")
                continue
            existing_scores[key] = scores
            pending.append(
                Keyword(
                    category=category,
                    phrase=phrase[:255],
                    phrase_norm=phrase_norm[:255],
                    match_mode=_match_mode(row, indexes, phrase),
                    is_active=_active(row, indexes),
                    score_name=score_name,
                    score_bio=score_bio,
                    score_posts=score_posts,
                    weight=int(round(score_name / 3)),
                )
            )
            if len(pending) >= 500:
                Keyword.objects.bulk_create(pending, batch_size=500, ignore_conflicts=True)
                report.created += len(pending)
                pending = []

        if pending:
            Keyword.objects.bulk_create(pending, batch_size=500, ignore_conflicts=True)
            report.created += len(pending)
        if report.created or report.categories_created or report.deleted:
            bump_keywords_version()
        return report
    finally:
        if workbook is not None:
            workbook.close()


def _select_sheet(workbook, sheet_name: str):
    if sheet_name:
        if sheet_name not in workbook.sheetnames:
            raise KeywordImportError(f"شیت «{sheet_name}» در فایل اکسل نیست.")
        return workbook[sheet_name]
    if FULL_SHEET in workbook.sheetnames:
        return workbook[FULL_SHEET]
    for worksheet in workbook.worksheets:
        first = next(worksheet.iter_rows(values_only=True), ())
        if CATEGORY_HEADER in first and PHRASE_HEADER in first:
            return worksheet
    raise KeywordImportError(
        f"شیت «{FULL_SHEET}» و شیت دیگری با ستون‌های «دسته» و «کلیدواژه» پیدا نشد."
    )


def _header_indexes(header) -> dict[str, int]:
    names = [str(value).strip() if value is not None else "" for value in header]
    missing = [name for name in (CATEGORY_HEADER, PHRASE_HEADER) if name not in names]
    if missing:
        raise KeywordImportError(
            "ستون‌های ضروری اکسل پیدا نشد: " + "، ".join(missing)
        )
    return {name: index for index, name in enumerate(names)}


def _cell(row, index: int) -> str:
    if index < 0 or index >= len(row) or row[index] is None:
        return ""
    return str(row[index]).strip()


def _scores(row, indexes: dict[str, int]) -> tuple[float, float, float]:
    """Read اسم/بیو/پیام; fall back to the «نوع» preset when a cell is empty."""
    type_name = _cell(row, indexes.get(TYPE_HEADER, -1))
    fallback = TYPE_SCORES.get(type_name, TYPE_SCORES["قوی"])
    values = []
    for header, default in zip(
        (NAME_SCORE_HEADER, BIO_SCORE_HEADER, POSTS_SCORE_HEADER), fallback
    ):
        raw = _cell(row, indexes.get(header, -1))
        if not raw:
            values.append(float(default))
            continue
        try:
            values.append(float(raw))
        except ValueError:
            values.append(float(default))
    return values[0], values[1], values[2]


def _same_scores(
    left: tuple[float, float, float], right: tuple[float, float, float]
) -> bool:
    return all(abs(a - b) < 1e-9 for a, b in zip(left, right))


_MATCH_MODE_ALIASES = {
    "exact": Keyword.MatchMode.EXACT,
    "prefix": Keyword.MatchMode.PREFIX,
    "contains": Keyword.MatchMode.CONTAINS,
    "دقیق": Keyword.MatchMode.EXACT,
    "پیشوند": Keyword.MatchMode.PREFIX,
    "شامل": Keyword.MatchMode.CONTAINS,
}

_ACTIVE_TRUE = {"1", "true", "yes", "on", "بله", "فعال"}
_ACTIVE_FALSE = {"0", "false", "no", "off", "خیر", "غیرفعال"}


def _match_mode(row, indexes: dict[str, int], phrase: str) -> str:
    raw = _cell(row, indexes.get(MATCH_MODE_HEADER, -1)).lower()
    if raw in _MATCH_MODE_ALIASES:
        return _MATCH_MODE_ALIASES[raw]
    return default_match_mode(phrase)


def _active(row, indexes: dict[str, int]) -> bool:
    raw = _cell(row, indexes.get(ACTIVE_HEADER, -1)).lower()
    if raw in _ACTIVE_FALSE:
        return False
    if raw in _ACTIVE_TRUE:
        return True
    return True


def _sample(report: KeywordImportReport, row, indexes, reason: str) -> None:
    if len(report.samples) >= 20:
        return
    report.samples.append(
        {
            "category": _cell(row, indexes[CATEGORY_HEADER]),
            "phrase": _cell(row, indexes[PHRASE_HEADER]),
            "reason": reason,
        }
    )


def read_workbook_structure(path) -> dict:
    """Return the real sheet/column structure (used by reports and tests)."""
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        result = []
        for worksheet in workbook.worksheets:
            rows = worksheet.iter_rows(values_only=True)
            header = next(rows, ())
            result.append(
                {
                    "sheet": worksheet.title,
                    "columns": [str(value) if value is not None else "" for value in header],
                    "rows": worksheet.max_row - 1 if header else 0,
                }
            )
        return {"sheets": result, "sheet_names": list(workbook.sheetnames)}
    finally:
        workbook.close()
