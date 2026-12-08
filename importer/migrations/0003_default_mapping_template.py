"""Create the default mapping for the current 44-column channel export."""

from django.db import migrations

HEADERS = [
    "شناسه کانال",
    "نام کانال",
    "بیو",
    "تعداد اعضا",
    "نرخ بازدید",
    "درصد بازدید",
    "میانگین بازدید سه پست قدیمی",
    "تعداد پست قدیمی منتخب",
    "وضعیت",
    "توضیحات",
    "زمان مبنا",
    "مرز ۲۴ ساعت",
    "زمان استخراج",
    "نوع نتیجه",
    "پست آخر 1 شناسه",
    "پست آخر 1 متن",
    "پست آخر 1 بازدید",
    "پست آخر 1 زمان انتشار",
    "پست آخر 1 فورواردی",
    "پست آخر 2 شناسه",
    "پست آخر 2 متن",
    "پست آخر 2 بازدید",
    "پست آخر 2 زمان انتشار",
    "پست آخر 2 فورواردی",
    "پست آخر 3 شناسه",
    "پست آخر 3 متن",
    "پست آخر 3 بازدید",
    "پست آخر 3 زمان انتشار",
    "پست آخر 3 فورواردی",
    "پست قبل ۲۴ ساعت 1 شناسه",
    "پست قبل ۲۴ ساعت 1 متن",
    "پست قبل ۲۴ ساعت 1 بازدید",
    "پست قبل ۲۴ ساعت 1 زمان انتشار",
    "پست قبل ۲۴ ساعت 1 فورواردی",
    "پست قبل ۲۴ ساعت 2 شناسه",
    "پست قبل ۲۴ ساعت 2 متن",
    "پست قبل ۲۴ ساعت 2 بازدید",
    "پست قبل ۲۴ ساعت 2 زمان انتشار",
    "پست قبل ۲۴ ساعت 2 فورواردی",
    "پست قبل ۲۴ ساعت 3 شناسه",
    "پست قبل ۲۴ ساعت 3 متن",
    "پست قبل ۲۴ ساعت 3 بازدید",
    "پست قبل ۲۴ ساعت 3 زمان انتشار",
    "پست قبل ۲۴ ساعت 3 فورواردی",
]

FIELDS = {
    "channel_id": "شناسه کانال",
    "name": "نام کانال",
    "members": "تعداد اعضا",
    "bio": "بیو",
    "view_rate": "نرخ بازدید",
    "view_percent": "درصد بازدید",
    "avg_views_old": "میانگین بازدید سه پست قدیمی",
    "status": "وضعیت",
    "extracted_at": "زمان استخراج",
    "result_type": "نوع نتیجه",
    "note": "توضیحات",
}


def _blocks():
    blocks = []
    for kind, group, prefix in (
        ("latest", "پست آخر", "پست آخر"),
        ("older", "پست قبل ۲۴ ساعت", "پست قبل ۲۴ ساعت"),
    ):
        for position in (1, 2, 3):
            blocks.append(
                {
                    "key": f"{kind}:{position}:default",
                    "group": group,
                    "label": f"{group} {position}",
                    "kind": kind,
                    "position": position,
                    "enabled": True,
                    "fields": {
                        "id": f"{prefix} {position} شناسه",
                        "text": f"{prefix} {position} متن",
                        "views": f"{prefix} {position} بازدید",
                        "published_at": f"{prefix} {position} زمان انتشار",
                        "forwarded": f"{prefix} {position} فورواردی",
                    },
                }
            )
    return blocks


def create_default(apps, schema_editor):
    MappingTemplate = apps.get_model("importer", "MappingTemplate")
    if MappingTemplate.objects.filter(name="ساختار ۴۴ ستونی (نمونه فعلی)").exists():
        return
    from importer.field_specs import header_fingerprint

    MappingTemplate.objects.create(
        name="ساختار ۴۴ ستونی (نمونه فعلی)",
        data_type="channels",
        mapping={
            "fields": FIELDS,
            "percent_unit": "percent",
            "status_default": "complete",
            "keyword_default_type": "strong",
            "post_blocks": _blocks(),
        },
        headers=HEADERS,
        header_fingerprint=header_fingerprint(HEADERS),
    )


def remove_default(apps, schema_editor):
    MappingTemplate = apps.get_model("importer", "MappingTemplate")
    MappingTemplate.objects.filter(name="ساختار ۴۴ ستونی (نمونه فعلی)").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("importer", "0002_mappingtemplate_importjob_data_type_and_more"),
    ]

    operations = [
        migrations.RunPython(create_default, remove_default),
    ]
