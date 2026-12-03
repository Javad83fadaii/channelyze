"""Run automatic categorization from the command line."""

from django.core.management.base import BaseCommand

from categories.engine import categorize_channels, preview_categorization
from categories.models import Category


class Command(BaseCommand):
    help = "دسته‌بندی خودکار کانال‌ها بر اساس کلیدواژه‌ها"

    def add_arguments(self, parser):
        parser.add_argument(
            "--only-uncategorized",
            action="store_true",
            help="فقط کانال‌هایی که هیچ دسته غیرمستثنی ندارند",
        )
        parser.add_argument(
            "--preview",
            nargs="?",
            const=1000,
            type=int,
            default=None,
            metavar="N",
            help="پیش‌نمایش بدون ذخیره روی N کانال تصادفی (پیش‌فرض ۱۰۰۰؛ ۰ = همه)",
        )

    def handle(self, *args, **options):
        if options["preview"] is not None:
            self._preview(options)
            return
        report = categorize_channels(
            only_uncategorized=options["only_uncategorized"]
        )
        self.stdout.write(
            f"دسته‌بندی — {'فقط بدون دسته' if report.only_uncategorized else 'همه کانال‌ها'}"
        )
        self.stdout.write(f"  کل کانال‌ها        : {report.total_channels}")
        self.stdout.write(f"  کانال دسته‌بندی‌شده : {report.categorized}")
        self.stdout.write(f"  رکورد ساخته‌شده    : {report.links_created}")
        self.stdout.write(f"  مستثنی‌شده         : {report.skipped_excluded}")
        self.stdout.write(f"  قوی / محتمل        : {report.strong_links} / {report.probable_links}")
        self.stdout.write(f"  فروشنده (is_shop)  : {report.shops}")
        self.stdout.write(f"  زمان               : {report.elapsed:.2f} ثانیه")
        names = dict(Category.objects.values_list("id", "name"))
        for category_id, count in sorted(
            report.per_category.items(), key=lambda item: (-item[1], item[0])
        ):
            self.stdout.write(f"    {names.get(category_id, category_id)}: {count}")

    def _preview(self, options) -> None:
        preview = preview_categorization(
            sample_size=options["preview"],
            only_uncategorized=options["only_uncategorized"],
        )
        settings = preview.settings
        self.stdout.write(
            "پیش‌نمایش دسته‌بندی (بدون ذخیره) — "
            f"{preview.sample_size} از {preview.total_channels} کانال"
        )
        self.stdout.write(
            "  تنظیمات: "
            f"min_score={settings['min_score']}، "
            f"posts_cap={settings['posts_cap']}، "
            f"posts_only_min_score={settings['posts_only_min_score']}، "
            f"strong_score={settings['strong_score']}، "
            f"relative_cutoff={settings['relative_cutoff']}٪، "
            f"max_categories={settings['max_categories']}، "
            f"post_limit={settings['post_limit']}"
        )
        self.stdout.write(f"  زمان: {preview.elapsed:.2f} ثانیه")
        self.stdout.write(
            "  هیستوگرام تعداد دسته: "
            + "، ".join(
                f"{item['label']}={item['count']}"
                for item in preview.histogram
            )
        )
        self.stdout.write(
            f"  بدون دسته: {preview.uncategorized} "
            f"({preview.uncategorized_percent}٪)"
        )
        self.stdout.write(
            f"  فروشنده / قوی / محتمل: {preview.shops} / "
            f"{preview.strong_links} / {preview.probable_links}"
        )
        self.stdout.write("  تعداد کانال در هر دسته:")
        for item in preview.per_category:
            self.stdout.write(f"    {item['name']}: {item['count']}")

        self.stdout.write("  ۲۰ کانال تصادفی:")
        for channel in preview.random_channels:
            shop = " [فروشنده]" if channel["is_shop"] else ""
            self.stdout.write(
                f"    - {channel['channel_id']}{shop} | {channel['name']} | "
                + self._categories_text(channel["categories"])
            )

        self.stdout.write("  ۱۰ کانال با بیشترین تعداد دسته:")
        for channel in preview.top_channels:
            shop = " [فروشنده]" if channel["is_shop"] else ""
            self.stdout.write(
                f"    {len(channel['categories'])} | "
                f"{channel['channel_id']}{shop} | {channel['name']} | "
                + self._categories_text(channel["categories"])
            )

    @staticmethod
    def _categories_text(categories) -> str:
        if not categories:
            return "(بدون دسته)"
        return " || ".join(
            f"{category['name']} (score={category['score']:g}, "
            f"{category['level']}, {category['source']}, rank={category['rank']}): "
            + "، ".join(category["matched_keywords"])
            for category in categories
        )
