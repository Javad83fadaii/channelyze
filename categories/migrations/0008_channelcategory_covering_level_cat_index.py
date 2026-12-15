from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("categories", "0007_categorizationsettings_categorized_version_and_more"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="channelcategory",
            index=models.Index(
                fields=["channel", "is_excluded", "level", "category"],
                name="cc_ch_excl_level_cat_idx",
            ),
        ),
    ]
