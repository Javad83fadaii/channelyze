"""Field catalog, Persian/English header synonyms and post-block detection.

Keeping the synonyms in one place makes the automatic mapping predictable and
easy to extend.  ``required`` means the user must map a column before an
import can start; a mapped column may still contain empty cells, and empty
cells simply leave that value unset.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Iterable

from core.text import normalize_fa

DATA_CHANNELS = "channels"
DATA_KEYWORDS = "keywords"
DATA_TYPES = (
    (DATA_CHANNELS, "کانال‌ها"),
    (DATA_KEYWORDS, "کلیدواژه‌ها"),
)

STATUS_DEFAULT_CHOICES = (
    ("complete", "کامل"),
    ("low_activity", "کم‌فعال"),
    ("no_data", "بدون داده"),
    ("not_found", "موجود نیست"),
)

PERCENT_UNITS = (
    ("auto", "تشخیص خودکار"),
    ("percent", "درصد"),
    ("ratio", "نسبت (۰ تا ۱)"),
)

KEYWORD_TYPES = (
    ("strong", "قوی (۶/۴/۲)"),
    ("weak", "ضعیف (۳/۲/۱)"),
    ("penalty", "جریمه (-۶/-۴/۰)"),
)

KEYWORD_TYPE_ALIASES = {
    "strong": "strong",
    "weak": "weak",
    "penalty": "penalty",
    "قوی": "strong",
    "ضعیف": "weak",
    "جریمه": "penalty",
    "ضد": "penalty",
    "ضد جریمه": "penalty",
}

MATCH_MODE_ALIASES = {
    "exact": "exact",
    "prefix": "prefix",
    "contains": "contains",
    "دقیق": "exact",
    "پیشوند": "prefix",
    "شامل": "contains",
}

POST_FIELDS = {
    "id": {
        "label": "شناسه",
        "synonyms": ("شناسه", "ایدی", "id", "post id", "message id", "msg id"),
    },
    "text": {
        "label": "متن",
        "synonyms": ("متن", "متن پست", "text", "caption", "message", "body"),
    },
    "views": {
        "label": "بازدید",
        "synonyms": ("بازدید", "ویو", "views", "view count", "viewcount"),
    },
    "published_at": {
        "label": "زمان انتشار",
        "synonyms": (
            "زمان انتشار",
            "تاریخ انتشار",
            "زمان",
            "تاریخ",
            "published at",
            "published",
            "date",
            "time",
        ),
    },
    "forwarded": {
        "label": "فورواردی",
        "synonyms": ("فورواردی", "فوروارد", "forwarded", "is forwarded", "forward"),
    },
}


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    required: bool
    synonyms: tuple[str, ...]
    effect: str = ""
    kind: str = "text"  # text/int/float/datetime/status/bool


CHANNEL_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "channel_id",
        "شناسه کانال",
        True,
        (
            "شناسه کانال",
            "شناسه",
            "ایدی",
            "آیدی",
            "id",
            "channel id",
            "channel_id",
            "username",
            "user name",
            "یوزرنیم",
        ),
        kind="text",
    ),
    FieldSpec(
        "name",
        "نام کانال",
        True,
        ("نام کانال", "نام", "عنوان", "name", "title", "channel name"),
        kind="text",
    ),
    FieldSpec(
        "members",
        "تعداد اعضا",
        True,
        (
            "تعداد اعضا",
            "اعضا",
            "ممبر",
            "اعضای کانال",
            "members",
            "member count",
            "subscribers",
            "subscriber count",
        ),
        kind="int",
    ),
    FieldSpec(
        "bio",
        "بیو",
        False,
        ("بیو", "درباره", "درباره کانال", "bio", "about", "description"),
        effect="بدون بیو، دسته‌بندی فقط از نام و پست‌ها انجام می‌شود.",
    ),
    FieldSpec(
        "view_percent",
        "درصد بازدید",
        False,
        (
            "درصد بازدید",
            "درصد ویو",
            "درصد",
            "view percent",
            "view_percent",
            "percent",
        ),
        effect="بدون درصد بازدید، فیلتر و ستون درصد در برنامه پنهان می‌شود.",
        kind="float",
    ),
    FieldSpec(
        "view_rate",
        "نرخ بازدید",
        False,
        ("نرخ بازدید", "نرخ", "view rate", "view_rate", "rate"),
        effect="بدون نرخ بازدید، این مقدار خالی می‌ماند؛ درصد مستقل از آن است.",
        kind="float",
    ),
    FieldSpec(
        "avg_views_old",
        "میانگین بازدید سه پست قدیمی",
        False,
        (
            "میانگین بازدید سه پست قدیمی",
            "میانگین بازدید",
            "میانگین ویو",
            "avg views",
            "average views",
            "avg_views_old",
        ),
        effect="بدون میانگین بازدید، محاسبه خودکار درصد بازدید ممکن نیست.",
        kind="float",
    ),
    FieldSpec(
        "status",
        "وضعیت",
        False,
        ("وضعیت", "status", "state"),
        effect="بدون ستون وضعیت، مقدار پیش‌فرض انتخاب‌شده برای همه ردیف‌ها ثبت می‌شود.",
        kind="status",
    ),
    FieldSpec(
        "extracted_at",
        "زمان استخراج",
        False,
        ("زمان استخراج", "تاریخ استخراج", "extracted at", "extracted_at", "extract time"),
        effect="بدون زمان استخراج، تشخیص ردیف قدیمی‌تر هنگام آپدیت ممکن نیست.",
        kind="datetime",
    ),
    FieldSpec(
        "result_type",
        "نوع نتیجه",
        False,
        ("نوع نتیجه", "نتیجه", "result type", "result_type"),
        effect="بدون نوع نتیجه، این فیلد در جزئیات کانال نمایش داده نمی‌شود.",
    ),
    FieldSpec(
        "note",
        "توضیحات",
        False,
        ("توضیحات", "یادداشت", "note", "notes", "description"),
        effect="بدون توضیحات، بخش یادداشت در جزئیات کانال پنهان می‌شود.",
    ),
)

KEYWORD_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "category",
        "دسته",
        True,
        ("دسته", "دسته بندی", "گروه دسته", "category", "category name"),
        kind="text",
    ),
    FieldSpec(
        "phrase",
        "کلیدواژه",
        True,
        ("کلیدواژه", "کلمه", "کلمات", "عبارت", "keyword", "phrase", "word"),
        kind="text",
    ),
    FieldSpec(
        "group",
        "گروه",
        False,
        ("گروه", "group", "category group"),
        effect="بدون گروه، دسته در گروه «بدون گروه» قرار می‌گیرد.",
    ),
    FieldSpec(
        "type",
        "نوع",
        False,
        ("نوع", "نوع کلیدواژه", "type", "strength"),
        effect="بدون نوع و امتیاز، «نوع پیش‌فرض» انتخاب‌شده استفاده می‌شود.",
    ),
    FieldSpec(
        "score_name",
        "امتیاز نام",
        False,
        ("اسم", "امتیاز نام", "score name", "score_name", "name score"),
        effect="اگر خالی باشد، امتیاز پیش‌فرض نوع استفاده می‌شود.",
        kind="float",
    ),
    FieldSpec(
        "score_bio",
        "امتیاز بیو",
        False,
        ("بیو", "امتیاز بیو", "score bio", "score_bio", "bio score"),
        effect="اگر خالی باشد، امتیاز پیش‌فرض نوع استفاده می‌شود.",
        kind="float",
    ),
    FieldSpec(
        "score_posts",
        "امتیاز پست",
        False,
        ("پیام", "امتیاز پست", "امتیاز پیام", "score posts", "score_posts", "posts score"),
        effect="اگر خالی باشد، امتیاز پیش‌فرض نوع استفاده می‌شود.",
        kind="float",
    ),
    FieldSpec(
        "match_mode",
        "حالت تطبیق",
        False,
        ("حالت تطبیق", "نحوه تطبیق", "match mode", "match_mode", "match"),
        effect="بدون حالت تطبیق، حالت پیش‌فرض بر اساس طول عبارت انتخاب می‌شود.",
    ),
    FieldSpec(
        "active",
        "فعال",
        False,
        ("فعال", "وضعیت فعال", "active", "enabled"),
        effect="بدون ستون فعال، همه کلیدواژه‌ها فعال ثبت می‌شوند.",
        kind="bool",
    ),
)

FIELDS_BY_TYPE = {
    DATA_CHANNELS: CHANNEL_FIELDS,
    DATA_KEYWORDS: KEYWORD_FIELDS,
}

_POST_FIELD_LOOKUP = {
    field_key: tuple(normalize_fa(value) for value in spec["synonyms"])
    for field_key, spec in POST_FIELDS.items()
}

_POST_NUMBER_RE = re.compile(r"(\d+)\s*$")
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_header(value) -> str:
    """Normalize a header for comparison, keeping it readable for humans."""
    text = normalize_fa(str(value or ""))
    for char in ("_", "-", "‌"):
        text = text.replace(char, " ")
    return " ".join(text.split())


def field_specs(data_type: str) -> tuple[FieldSpec, ...]:
    return FIELDS_BY_TYPE.get(data_type, CHANNEL_FIELDS)


def required_labels(data_type: str) -> list[str]:
    return [spec.label for spec in field_specs(data_type) if spec.required]


def all_expected_headers(data_type: str) -> list[str]:
    """Header names used to choose the most relevant Excel sheet."""
    values: list[str] = []
    for spec in field_specs(data_type):
        values.extend(spec.synonyms)
    if data_type == DATA_CHANNELS:
        values.extend(
            [
                "پست آخر",
                "پست قبل ۲۴ ساعت",
                "post",
                "latest",
                "older",
            ]
        )
    return values


def header_fingerprint(headers: Iterable[str]) -> str:
    joined = "\n".join(normalize_header(value) for value in headers)
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()


def auto_map(headers: list[str], data_type: str) -> dict[str, str]:
    """Return ``{field_key: header}`` using exact, prefix and contains matches."""
    normalized = [(header, normalize_header(header)) for header in headers]
    used: set[str] = set()
    mapping: dict[str, str] = {}
    specs = sorted(field_specs(data_type), key=lambda item: not item.required)
    for spec in specs:
        synonyms = [normalize_header(value) for value in spec.synonyms]
        best_header = ""
        best_score = 0
        for header, name in normalized:
            if header in used or not name:
                continue
            score = 0
            for synonym in synonyms:
                if not synonym:
                    continue
                if name == synonym:
                    score = max(score, 100)
                elif name.startswith(synonym + " ") or name.endswith(" " + synonym):
                    score = max(score, 70)
                elif synonym in name:
                    score = max(score, 40)
            if score > best_score:
                best_score = score
                best_header = header
        if best_header:
            mapping[spec.key] = best_header
            used.add(best_header)
    return mapping


def _field_values(mapping: dict | None) -> dict:
    """Accept both a flat ``{field: header}`` dict and a nested mapping."""
    if not isinstance(mapping, dict):
        return {}
    nested = mapping.get("fields")
    return nested if isinstance(nested, dict) else mapping


def missing_required(mapping: dict, data_type: str) -> list[str]:
    fields = _field_values(mapping)
    return [
        spec.label
        for spec in field_specs(data_type)
        if spec.required and not fields.get(spec.key)
    ]


def field_status(mapping: dict, data_type: str, auto: dict | None = None) -> dict[str, str]:
    """Return ``auto``/``manual``/``unmapped`` for every field."""
    auto = auto or {}
    fields = _field_values(mapping)
    result = {}
    for spec in field_specs(data_type):
        current = fields.get(spec.key)
        if not current:
            result[spec.key] = "unmapped"
        elif auto.get(spec.key) == current:
            result[spec.key] = "auto"
        else:
            result[spec.key] = "manual"
    return result


# --- Post blocks ------------------------------------------------------------


@dataclass
class PostBlock:
    key: str
    group: str
    label: str
    kind: str
    position: int
    fields: dict[str, str] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        return not any(self.fields.values())


def detect_post_blocks(headers: list[str]) -> list[PostBlock]:
    """Cluster post columns into blocks by ``(group label, number)``.

    Examples that are recognised out of the box::

        پست آخر 1 شناسه / پست آخر 1 متن
        پست قبل ۲۴ ساعت 3 بازدید
        post_5_text / post 5 views
        latest_post_2_date
    """
    blocks: dict[tuple[str, int], PostBlock] = {}
    for header in headers:
        name = normalize_header(header)
        if "پست" not in name and "post" not in name:
            continue
        field_key = ""
        remainder = ""
        for candidate, synonyms in _POST_FIELD_LOOKUP.items():
            for synonym in synonyms:
                if not synonym:
                    continue
                if name.endswith(" " + synonym) or name == synonym:
                    field_key = candidate
                    remainder = name[: -len(synonym)].strip()
                    break
            if field_key:
                break
        if not field_key:
            continue
        match = _POST_NUMBER_RE.search(remainder)
        if match:
            position = int(match.group(1))
            group = remainder[: match.start()].strip()
        else:
            position = 1
            group = remainder.strip()
        if not group:
            group = "پست"
        kind = _kind_for_group(group)
        key = f"{kind}:{position}:{hashlib.sha1(group.encode('utf-8')).hexdigest()[:6]}"
        block = blocks.get((group, position))
        if block is None:
            block = PostBlock(
                key=key,
                group=group,
                label=f"{group} {position}".strip(),
                kind=kind,
                position=position,
            )
            blocks[(group, position)] = block
        block.fields[field_key] = header

    order = {"latest": 0, "older": 1, "other": 2}
    return sorted(
        blocks.values(),
        key=lambda item: (order.get(item.kind, 3), item.position, item.group),
    )


def _kind_for_group(group: str) -> str:
    normalized = normalize_header(group)
    if "اخر" in normalized or "latest" in normalized or "last" in normalized:
        return "latest"
    if (
        ("قبل" in normalized and "24" in normalized)
        or "older" in normalized
        or "before 24" in normalized
    ):
        return "older"
    return "other"


def post_block_label(kind: str) -> str:
    return {"latest": "آخر", "older": "قدیمی‌تر", "other": "دیگر"}.get(kind, "دیگر")
