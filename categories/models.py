"""Category, keyword and channel-category models."""

from django.db import models

from core.text import normalize_fa

# The workbook puts the seven commercial categories in this group.
COMMERCIAL_GROUP = "تجاری و فروش"


class Category(models.Model):
    """A thematic category for channels."""

    name = models.CharField("نام", max_length=120, unique=True)
    group = models.CharField("گروه", max_length=120, blank=True)
    color = models.CharField("رنگ", max_length=7, default="#2f6fed")
    is_commercial = models.BooleanField(
        "تجاری",
        default=False,
        help_text="دسته‌های تجاری در محاسبه is_shop استفاده می‌شوند.",
    )
    is_active = models.BooleanField("فعال", default=True)

    class Meta:
        verbose_name = "دسته"
        verbose_name_plural = "دسته‌ها"

    def __str__(self):
        return self.name


class Keyword(models.Model):
    """A keyword that helps matching channels to a category."""

    class MatchMode(models.TextChoices):
        EXACT = "exact", "دقیق"
        PREFIX = "prefix", "پیشوند"
        CONTAINS = "contains", "شامل"

    category = models.ForeignKey(
        Category,
        on_delete=models.CASCADE,
        related_name="keywords",
        verbose_name="دسته",
    )
    phrase = models.CharField("عبارت", max_length=255)
    phrase_norm = models.CharField("عبارت نرمال‌شده", max_length=255, blank=True)
    match_mode = models.CharField(
        "حالت تطبیق",
        max_length=10,
        choices=MatchMode.choices,
        default=MatchMode.PREFIX,
    )
    weight = models.SmallIntegerField(
        "وزن (منسوخ)",
        default=1,
        help_text="برای سازگاری با نسخه قبل نگه داشته شده است؛ موتور از امتیازهای منبع استفاده می‌کند.",
    )
    score_name = models.FloatField(
        "امتیاز نام",
        default=6,
        help_text="امتیازی که تطبیق این کلیدواژه در نام کانال می‌دهد.",
    )
    score_bio = models.FloatField(
        "امتیاز بیو",
        default=4,
        help_text="امتیازی که تطبیق این کلیدواژه در بیو کانال می‌دهد.",
    )
    score_posts = models.FloatField(
        "امتیاز پست‌ها",
        default=2,
        help_text="امتیاز هر پست متمایز (تا سقف post_limit)؛ برای جریمه صفر است.",
    )
    is_active = models.BooleanField("فعال", default=True)
    match_count = models.PositiveIntegerField(
        "تعداد کانال تطبیق‌خورده",
        default=0,
        help_text="تعداد کانال‌هایی که این کلیدواژه در آن‌ها تطبیق خورده است؛ در دسته‌بندی مجدد به‌روز می‌شود.",
    )

    class Meta:
        verbose_name = "کلیدواژه"
        verbose_name_plural = "کلیدواژه‌ها"
        indexes = [
            models.Index(fields=["phrase_norm"], name="kw_phrase_norm_idx"),
            models.Index(fields=["match_count"], name="kw_match_count_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["category", "phrase_norm"],
                name="kw_category_phrase_uniq",
            ),
        ]

    def __str__(self):
        return self.phrase

    def save(self, *args, **kwargs):
        # Keywords are edited one by one in the admin, so the normalized
        # form can be filled here. Channels and posts are imported in bulk
        # and call normalize_fa themselves.
        self.phrase_norm = normalize_fa(self.phrase)
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"phrase_norm"}
        super().save(*args, **kwargs)


class ChannelCategory(models.Model):
    """The scored link between a channel and a category."""

    class Source(models.TextChoices):
        NAME = "name", "نام"
        BIO = "bio", "بیو"
        POSTS = "posts", "پست‌ها"

    class SourceType(models.TextChoices):
        AUTO = "auto", "خودکار"
        MANUAL = "manual", "دستی"

    class Level(models.TextChoices):
        STRONG = "strong", "قوی"
        PROBABLE = "probable", "محتمل"

    channel = models.ForeignKey(
        "channels.Channel",
        on_delete=models.CASCADE,
        related_name="channel_categories",
        verbose_name="کانال",
    )
    category = models.ForeignKey(
        Category,
        on_delete=models.CASCADE,
        related_name="channel_categories",
        verbose_name="دسته",
    )
    score = models.FloatField("امتیاز", default=0)
    source = models.CharField("منبع تطبیق", max_length=10, choices=Source.choices)
    source_type = models.CharField(
        "نوع منبع",
        max_length=10,
        choices=SourceType.choices,
        default=SourceType.AUTO,
    )
    matched_keywords = models.JSONField(
        "کلیدواژههای تطبیقخورده", default=list, blank=True
    )
    rank = models.PositiveSmallIntegerField(
        "رتبه",
        default=0,
        help_text="۱ = دسته اصلی کانال؛ رکوردهای دستی صفر می‌مانند.",
    )
    level = models.CharField(
        "سطح",
        max_length=8,
        choices=Level.choices,
        default=Level.PROBABLE,
        help_text="قوی اگر امتیاز به آستانه strong_score برسد؛ وگرنه محتمل.",
    )
    is_excluded = models.BooleanField(
        "مستثنی شده",
        default=False,
        help_text="وقتی کاربر دستی یک دسته خودکار را حذف میکند، رکورد manual با این پرچم میماند تا بازدستهبندی دوباره آن را اضافه نکند.",
    )

    class Meta:
        verbose_name = "دسته‌بندی کانال"
        verbose_name_plural = "دسته‌بندی کانال‌ها"
        constraints = [
            models.UniqueConstraint(
                fields=["channel", "category"],
                name="cc_channel_category_uniq",
            ),
        ]
        indexes = [
            # Stage 6 filter paths: channel-side EXISTS and category-side lookup.
            models.Index(
                fields=["channel", "is_excluded", "category"],
                name="cc_ch_excl_cat_idx",
            ),
            models.Index(
                fields=["category", "is_excluded", "channel"],
                name="cc_cat_excl_ch_idx",
            ),
            models.Index(
                fields=["channel", "is_excluded", "level"],
                name="cc_ch_excl_level_idx",
            ),
            models.Index(
                fields=["channel", "is_excluded", "rank"],
                name="cc_ch_excl_rank_idx",
            ),
            # Covers the category-count subquery when a level is selected:
            # channel, is_excluded and level are filtered, category is counted.
            models.Index(
                fields=["channel", "is_excluded", "level", "category"],
                name="cc_ch_excl_level_cat_idx",
            ),
        ]

    def __str__(self):
        return f"{self.channel.channel_id} → {self.category.name}"


class CategorizationSettings(models.Model):
    """Single-row settings for the automatic categorization engine."""

    min_score = models.PositiveSmallIntegerField("حداقل امتیاز", default=3)
    posts_cap = models.PositiveSmallIntegerField(
        "سقف امتیاز پست‌ها",
        default=6,
        help_text="بیشترین مجموع امتیاز پست‌ها برای یک دسته؛ ۰ = نامحدود.",
    )
    posts_only_min_score = models.PositiveSmallIntegerField(
        "حداقل امتیاز دسته فقط-پست",
        default=6,
        help_text="دسته‌ای که هیچ امتیازی از نام یا بیو نگرفته باید به این آستانه برسد.",
    )
    strong_score = models.PositiveSmallIntegerField(
        "آستانه دسته قوی",
        default=6,
        help_text="امتیاز لازم برای سطح «قوی»؛ کمتر از آن «محتمل» است.",
    )
    relative_cutoff = models.PositiveSmallIntegerField(
        "حداقل درصد از بهترین دسته",
        default=30,
        help_text="دسته‌ای می‌ماند که امتیازش حداقل این درصد از بهترین دسته همان کانال باشد؛ ۰ = غیرفعال.",
    )
    max_categories = models.PositiveSmallIntegerField(
        "حداکثر دسته هر کانال",
        default=4,
        help_text="پس از فیلترها فقط این تعداد دسته برتر می‌ماند؛ ۰ = نامحدود.",
    )
    post_limit = models.PositiveSmallIntegerField(
        "سقف پست‌های شمرده‌شده",
        default=2,
        help_text="حداکثر تعداد پست متمایز هر کانال که برای هر کلیدواژه در امتیازدهی شمرده می‌شود.",
    )
    frequent_threshold = models.PositiveSmallIntegerField(
        "آستانهٔ کلیدواژهٔ پرتکرار (درصد)",
        default=10,
        help_text="کلیدواژه‌ای که match_count آن بیش از این درصد از کل کانال‌ها باشد، «پرتکرار» نشان می‌گیرد.",
    )
    # Stage 6b: keyword changes bump keywords_version; a full categorization
    # stores the version it covered in categorized_version.
    keywords_version = models.PositiveIntegerField(
        "نسخهٔ کلیدواژه‌ها", default=0, editable=False
    )
    categorized_version = models.PositiveIntegerField(
        "نسخهٔ دسته‌بندی‌شده", default=0, editable=False
    )
    # Legacy stage-5 fields. The engine no longer reads them; they are kept so
    # existing databases and admin pages keep working.
    name_weight = models.PositiveSmallIntegerField("ضریب نام (منسوخ)", default=3)
    bio_weight = models.PositiveSmallIntegerField("ضریب بیو (منسوخ)", default=2)
    posts_weight = models.PositiveSmallIntegerField("ضریب پست‌ها (منسوخ)", default=1)

    class Meta:
        verbose_name = "تنظیمات دستهبندی"
        verbose_name_plural = "تنظیمات دستهبندی"

    def __str__(self):
        return (
            f"حداقل {self.min_score} — حداقل نسبت {self.relative_cutoff}٪ — "
            f"حداکثر {self.max_categories} دسته"
        )

    def save(self, *args, **kwargs):
        # There is only ever one settings row.
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls) -> "CategorizationSettings":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @classmethod
    def current(cls) -> "CategorizationSettings":
        """Saved row, or an unsaved instance with defaults.

        Preview code uses this so it can read the current settings without
        creating the singleton row as a side effect.
        """
        return cls.objects.filter(pk=1).first() or cls()


class CategorizationJob(models.Model):
    """One background categorization run."""

    class Status(models.TextChoices):
        PENDING = "pending", "در صف"
        RUNNING = "running", "در حال اجرا"
        DONE = "done", "پایان یافته"
        FAILED = "failed", "خطا"

    only_uncategorized = models.BooleanField("فقط بدون دسته", default=False)
    status = models.CharField(
        "وضعیت", max_length=10, choices=Status.choices, default=Status.PENDING
    )
    progress = models.PositiveSmallIntegerField("پیشرفت (درصد)", default=0)
    total_channels = models.PositiveIntegerField("کل کانال‌ها", default=0)
    categorized = models.PositiveIntegerField("کانال دسته‌بندی‌شده", default=0)
    links_created = models.PositiveIntegerField("دسته‌های ساخته‌شده", default=0)
    skipped_excluded = models.PositiveIntegerField("مستثنی‌شده", default=0)
    summary = models.JSONField("خلاصه", default=dict, blank=True)
    error = models.TextField("خطای اجرا", blank=True)
    started_at = models.DateTimeField("زمان شروع", null=True, blank=True)
    finished_at = models.DateTimeField("زمان پایان", null=True, blank=True)
    created_at = models.DateTimeField("زمان ساخت", auto_now_add=True)

    class Meta:
        verbose_name = "کار دسته‌بندی"
        verbose_name_plural = "کارهای دسته‌بندی"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status"], name="cat_job_status_idx")]

    def __str__(self):
        return f"دسته‌بندی ({self.get_status_display()})"

    @property
    def is_finished(self) -> bool:
        return self.status in {self.Status.DONE, self.Status.FAILED}
