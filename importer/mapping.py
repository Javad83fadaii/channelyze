"""Mapping helpers: automatic detection, percent units and post blocks."""

from __future__ import annotations

import math
from typing import Iterable

from .field_specs import (
    DATA_CHANNELS,
    DATA_KEYWORDS,
    auto_map,
    detect_post_blocks,
    field_specs,
    header_fingerprint,
    missing_required,
    normalize_header,
)


def build_mapping(headers: list[str], data_type: str) -> dict:
    """A complete, editable mapping for a fresh file."""
    mapping: dict = {
        "fields": auto_map(headers, data_type),
        "percent_unit": "auto",
        "status_default": "complete",
        "keyword_default_type": "strong",
        "post_blocks": [],
    }
    if data_type == DATA_CHANNELS:
        mapping["post_blocks"] = [
            {
                "key": block.key,
                "group": block.group,
                "label": block.label,
                "kind": block.kind,
                "position": block.position,
                "enabled": True,
                "fields": dict(block.fields),
            }
            for block in detect_post_blocks(headers)
        ]
    return mapping


def sanitize_mapping(mapping: dict | None, headers: list[str], data_type: str) -> dict:
    """Drop columns that are not present and fill every expected default."""
    mapping = dict(mapping or {})
    available = set(headers)
    fields = {
        key: value
        for key, value in (mapping.get("fields") or {}).items()
        if value in available
    }
    mapping["fields"] = fields
    mapping.setdefault("percent_unit", "auto")
    if mapping["percent_unit"] not in {"auto", "percent", "ratio"}:
        mapping["percent_unit"] = "auto"
    mapping.setdefault("status_default", "complete")
    mapping.setdefault("keyword_default_type", "strong")

    blocks = []
    for block in mapping.get("post_blocks") or []:
        block = dict(block)
        block_fields = {
            key: value
            for key, value in (block.get("fields") or {}).items()
            if value in available
        }
        if not block_fields:
            continue
        block["fields"] = block_fields
        block.setdefault("enabled", True)
        block.setdefault("kind", "other")
        block.setdefault("position", 1)
        block.setdefault("label", block.get("group") or "پست")
        block.setdefault("key", f"{block['kind']}:{block['position']}:{block['label']}")
        blocks.append(block)
    if data_type == DATA_CHANNELS:
        mapping["post_blocks"] = blocks
    else:
        mapping.pop("post_blocks", None)
    return mapping


def mapping_from_template(template_mapping: dict, headers: list[str], data_type: str) -> dict:
    """Adapt a saved mapping to a file, keeping exact header matches first."""
    base = build_mapping(headers, data_type)
    saved = sanitize_mapping(template_mapping, headers, data_type)
    if saved.get("fields"):
        # Saved names win where the same header still exists; auto-mapping fills
        # the rest so a slightly different export still works.
        base["fields"].update(saved["fields"])
    for key in ("percent_unit", "status_default", "keyword_default_type"):
        if saved.get(key):
            base[key] = saved[key]
    if data_type == DATA_CHANNELS and saved.get("post_blocks"):
        base["post_blocks"] = saved["post_blocks"]
    return base


def mapping_summary(mapping: dict, data_type: str) -> dict:
    """Counts and missing labels used by the mapping page."""
    mapping = sanitize_mapping(mapping, list((mapping.get("fields") or {}).values()), data_type)
    mapped = sum(1 for value in (mapping.get("fields") or {}).values() if value)
    total = len(field_specs(data_type))
    return {
        "mapped": mapped,
        "total": total,
        "missing": missing_required(mapping, data_type),
        "fingerprint": header_fingerprint((mapping.get("fields") or {}).values()),
    }


def guess_percent_unit(values: Iterable) -> str:
    """All numeric values ≤ 1 means the column is a ratio, not a percent."""
    numbers: list[float] = []
    for value in values:
        number = _as_float(value)
        if number is None:
            continue
        numbers.append(abs(number))
    if not numbers:
        return "percent"
    return "ratio" if all(number <= 1.0 for number in numbers) else "percent"


def _as_float(value) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(float(value)) else None
    text = str(value).strip().translate(
        str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    )
    for separator in (",", "٬", "\u066c", " ", "\u00a0"):
        text = text.replace(separator, "")
    text = text.replace("٫", ".").replace("\u066b", ".")
    try:
        return float(text)
    except ValueError:
        return None


def template_similarity(saved_headers: Iterable[str], headers: list[str]) -> float:
    """Jaccard-like similarity used to suggest a saved template."""
    saved = {normalize_header(value) for value in saved_headers if value}
    current = {normalize_header(value) for value in headers if value}
    if not saved or not current:
        return 0.0
    return len(saved & current) / len(saved | current)
