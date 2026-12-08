"""Shared helpers for the importer management commands."""

from __future__ import annotations

import json
from pathlib import Path

from django.core.management.base import CommandError

from .mapping import mapping_from_template
from .models import MappingTemplate


def load_mapping_option(raw: str, data_type: str, path: Path, source: dict | None = None):
    """Return a mapping dict for ``--mapping`` (template name or JSON file).

    Returns ``None`` when no option was given (the importer auto-maps). The
    template/JSON mapping is adapted to the actual file headers so a reordered
    export still works.
    """
    raw = (raw or "").strip()
    if not raw:
        return None

    candidate = Path(raw).expanduser()
    if candidate.suffix.lower() == ".json" or candidate.is_file():
        if not candidate.is_file():
            raise CommandError(f"فایل نگاشت پیدا نشد: {raw}")
        try:
            mapping = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CommandError(f"فایل نگاشت معتبر نیست: {exc}") from exc
    else:
        template = MappingTemplate.objects.filter(name=raw).first()
        if template is None:
            raise CommandError(f"قالب نگاشت با این نام پیدا نشد: {raw}")
        mapping = template.mapping

    from .field_specs import all_expected_headers
    from .readers import describe

    try:
        info = describe(
            path,
            sheet=(source or {}).get("sheet", ""),
            encoding=(source or {}).get("encoding", ""),
            delimiter=(source or {}).get("delimiter", ""),
            header_row=(source or {}).get("header_row", 1),
            expected_headers=all_expected_headers(data_type),
        )
    except Exception as exc:  # ReaderError is a plain Exception subclass
        raise CommandError(str(exc)) from exc
    return mapping_from_template(mapping, info.headers, data_type)
