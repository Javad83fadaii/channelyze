"""Mapping-driven keyword import shared by the wizard and the command.

The legacy ``categories.keyword_import`` module stays in place for the old
workspace drawer; this service adds CSV support, explicit column mapping and
the same add/replace modes for the unified importer.
"""

from __future__ import annotations

from pathlib import Path

from django.db import transaction

from categories.keyword_import import (
    KeywordImportError,
    KeywordImportReport,
    default_match_mode,
)
from categories.models import COMMERCIAL_GROUP, Category, Keyword
from categories.scoring import STRENGTH_SCORES, TYPE_SCORES
from categories.versions import bump_keywords_version, suspend_version_bumps
from core.text import normalize_fa

from .field_specs import (
    DATA_KEYWORDS,
    KEYWORD_TYPE_ALIASES,
    MATCH_MODE_ALIASES,
    all_expected_headers,
    missing_required,
)
from .mapping import build_mapping, sanitize_mapping
from .readers import ReaderError, describe, headers_of, iter_rows


def build_keyword_mapping(
    path: str | Path,
    *,
    source: dict | None = None,
    mapping: dict | None = None,
):
    info = describe(
        Path(path),
        encoding=(source or {}).get("encoding", ""),
        delimiter=(source or {}).get("delimiter", ""),
        sheet=(source or {}).get("sheet", ""),
        header_row=(source or {}).get("header_row", 1),
        expected_headers=all_expected_headers(DATA_KEYWORDS),
    )
    headers = headers_of(info)
    if mapping:
        resolved = sanitize_mapping(mapping, headers, DATA_KEYWORDS)
    else:
        resolved = build_mapping(headers, DATA_KEYWORDS)
    missing = missing_required(resolved, DATA_KEYWORDS)
    if missing:
        raise KeywordImportError(
            "ستون‌های ضروری نگاشت نشده‌اند: " + "، ".join(missing)
        )
    return resolved, headers, info.to_source()


def import_keywords_table(
    path: str | Path,
    *,
    mode: str = "add",
    mapping: dict | None = None,
    source: dict | None = None,
    dry_run: bool = False,
) -> KeywordImportReport:
    """Import keywords from CSV/XLSX using an explicit or automatic mapping.

    ``dry_run=True`` counts what would happen without writing to the database.
    """
    path = Path(path)
    if not path.is_file():
        raise KeywordImportError(f"فایل پیدا نشد: {path}")
    try:
        resolved, headers, source_spec = build_keyword_mapping(
            path, source=source, mapping=mapping
        )
    except ReaderError as exc:
        raise KeywordImportError(str(exc)) from exc

    report = KeywordImportReport(
        path=str(path),
        sheet=str((source_spec or {}).get("sheet") or ""),
        mode="replace" if mode == "replace" else "add",
    )
    index_by_header = {header: index for index, header in enumerate(headers)}
    fields = {
        key: index_by_header[header]
        for key, header in (resolved.get("fields") or {}).items()
        if header in index_by_header
    }
    default_type = resolved.get("keyword_default_type") or "strong"
    if default_type not in STRENGTH_SCORES:
        default_type = "strong"

    categories: dict[str, Category] = {
        category.name: category for category in Category.objects.all()
    }
    if mode == "replace":
        report.deleted = Keyword.objects.count()
        existing_scores: dict[tuple[str, str], tuple[float, float, float]] = {}
        if not dry_run:
            with suspend_version_bumps():
                deleted, _details = Keyword.objects.all().delete()
            report.deleted = deleted
    else:
        existing_scores = {
            (category_name, phrase_norm): (
                float(name or 0),
                float(bio or 0),
                float(posts or 0),
            )
            for category_name, phrase_norm, name, bio, posts in Keyword.objects.values_list(
                "category__name",
                "phrase_norm",
                "score_name",
                "score_bio",
                "score_posts",
            )
        }

    pending: list[Keyword] = []
    new_category_names: set[str] = set()
    rows = iter_rows(
        path,
        encoding=(source_spec or {}).get("encoding", ""),
        delimiter=(source_spec or {}).get("delimiter", ""),
        sheet=(source_spec or {}).get("sheet", ""),
        header_row=(source_spec or {}).get("header_row", 1),
    )
    try:
        for row_number, row in rows:
            if not row or not any(_text(value) for value in row):
                continue
            report.rows += 1
            category_name = _text(_cell(row, fields.get("category"))).strip()
            phrase = _text(_cell(row, fields.get("phrase"))).strip()
            if not category_name or not phrase:
                report.invalid += 1
                _sample(report, category_name, phrase, "دسته یا کلیدواژه خالی است.")
                continue
            group = _text(_cell(row, fields.get("group"))).strip()
            type_key = _keyword_type(_text(_cell(row, fields.get("type"))))
            if not type_key:
                type_key = default_type
            score_name, score_bio, score_posts = _scores(row, fields, type_key)
            phrase_norm = normalize_fa(phrase)
            category_key = category_name[:120]
            category = categories.get(category_key)
            if category is None:
                if category_key not in new_category_names:
                    new_category_names.add(category_key)
                    report.categories_created += 1
                if not dry_run:
                    category = Category.objects.create(
                        name=category_key,
                        group=group[:120],
                        is_commercial=group == COMMERCIAL_GROUP,
                    )
                    categories[category_key] = category
            elif group and not category.group and not dry_run:
                category.group = group[:120]
                category.is_commercial = group == COMMERCIAL_GROUP
                category.save(update_fields=["group", "is_commercial"])

            key = (category_key, phrase_norm)
            scores = (score_name, score_bio, score_posts)
            if key in existing_scores:
                report.duplicates += 1
                if _same_scores(existing_scores[key], scores):
                    report.unchanged += 1
                else:
                    report.score_differences += 1
                _sample(report, category_name, phrase, "تکراری")
                continue
            existing_scores[key] = scores
            if dry_run:
                report.created += 1
                continue
            pending.append(
                Keyword(
                    category=category,
                    phrase=phrase[:255],
                    phrase_norm=phrase_norm[:255],
                    match_mode=_match_mode(
                        _text(_cell(row, fields.get("match_mode"))), phrase
                    ),
                    is_active=_active(_cell(row, fields.get("active"))),
                    score_name=score_name,
                    score_bio=score_bio,
                    score_posts=score_posts,
                    weight=int(round(score_name / 3)),
                )
            )
            if len(pending) >= 500:
                Keyword.objects.bulk_create(
                    pending, batch_size=500, ignore_conflicts=True
                )
                report.created += len(pending)
                pending = []
    finally:
        rows.close()

    if pending:
        Keyword.objects.bulk_create(pending, batch_size=500, ignore_conflicts=True)
        report.created += len(pending)
    if not dry_run and (report.created or report.categories_created or report.deleted):
        bump_keywords_version()
    return report


def _scores(row, fields: dict[str, int], type_key: str) -> tuple[float, float, float]:
    defaults = STRENGTH_SCORES.get(type_key, STRENGTH_SCORES["strong"])
    values = []
    for field_key, default in zip(
        ("score_name", "score_bio", "score_posts"), defaults
    ):
        raw = _cell(row, fields.get(field_key))
        number = _as_float(raw)
        values.append(number if number is not None else float(default))
    return values[0], values[1], values[2]


def _keyword_type(raw: str) -> str:
    key = normalize_fa(raw)
    if not key:
        return ""
    if key in KEYWORD_TYPE_ALIASES:
        return KEYWORD_TYPE_ALIASES[key]
    for alias, value in KEYWORD_TYPE_ALIASES.items():
        if normalize_fa(alias) == key:
            return value
    if "قوی" in key or "strong" in key:
        return "strong"
    if "ضعیف" in key or "weak" in key:
        return "weak"
    if "جریمه" in key or "penalty" in key:
        return "penalty"
    return ""


def _match_mode(raw: str, phrase: str) -> str:
    key = normalize_fa(raw)
    if key in MATCH_MODE_ALIASES:
        return MATCH_MODE_ALIASES[key]
    for alias, value in MATCH_MODE_ALIASES.items():
        if normalize_fa(alias) == key:
            return value
    return default_match_mode(phrase)


def _active(raw) -> bool:
    if isinstance(raw, bool):
        return raw
    key = normalize_fa(_text(raw))
    if key in {"0", "false", "no", "off", "خیر", "غیرفعال"}:
        return False
    return True


def _same_scores(left, right) -> bool:
    return all(abs(a - b) < 1e-9 for a, b in zip(left, right))


def _cell(row, index):
    if index is None or index < 0 or index >= len(row):
        return None
    return row[index]


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "بله" if value else "خیر"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _as_float(value) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = _text(value).strip().translate(
        str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    )
    for separator in (",", "٬", "\u066c", " ", "\u00a0"):
        text = text.replace(separator, "")
    try:
        return float(text.replace("٫", "."))
    except ValueError:
        return None


def _sample(report, category, phrase, reason) -> None:
    if len(report.samples) >= 20:
        return
    report.samples.append(
        {"category": category, "phrase": phrase, "reason": reason}
    )
