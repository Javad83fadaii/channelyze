"""JSON backup of the keyword workspace before a replace import."""

from __future__ import annotations

import json
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from .models import Keyword


def backup_keywords(directory=None) -> Path:
    """Write every keyword to ``backups/keywords-YYYYmmdd-HHMMSS-ffffff.json``."""

    target = Path(directory or settings.BACKUPS_DIR)
    target.mkdir(parents=True, exist_ok=True)
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M%S-%f")
    path = target / f"keywords-{stamp}.json"
    rows = []
    for keyword in Keyword.objects.select_related("category").order_by("pk"):
        rows.append(
            {
                "id": keyword.pk,
                "category": keyword.category.name,
                "group": keyword.category.group,
                "phrase": keyword.phrase,
                "phrase_norm": keyword.phrase_norm,
                "match_mode": keyword.match_mode,
                "score_name": keyword.score_name,
                "score_bio": keyword.score_bio,
                "score_posts": keyword.score_posts,
                "is_active": keyword.is_active,
                "match_count": keyword.match_count,
            }
        )
    payload = {
        "created_at": timezone.now().isoformat(),
        "keyword_count": len(rows),
        "keywords": rows,
    }
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    return path
