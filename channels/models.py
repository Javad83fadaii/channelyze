"""Database models for channels, posts and admin handles."""

from django.db import models


class Channel(models.Model):
    """A channel row from the input CSV."""

    class Status(models.TextChoices):
        COMPLETE = "complete", "کامل"
        LOW_ACTIVITY = "low_activity", "کم‌فعال"
        NO_DATA = "no_data", "بدون داده"
        NOT_FOUND = "not_found", "موجود نیست"

    channel_id = models.CharField("شناسه کانال", max_length=64, unique=True)
    name = models.CharField("نام", max_length=255, blank=True)
    bio = models.TextField("بیو", blank=True)
    members = models.PositiveIntegerField(
        "تعداد اعضا",
        null=True,
        blank=True,
        help_text="برای کانال‌های «موجود نیست» خالی است.",
    )
    view_rate = models.FloatField(
        "نرخ بازدید",
        null=True,
        blank=True,
        help_text="میانگین بازدید پست‌های قدیمی تقسیم بر تعداد اعضا (بدون ضرب در ۱۰۰).",
    )
    view_percent = models.FloatField(
        "درصد بازدید",
        null=True,
        blank=True,
        help_text="نرخ بازدید × ۱۰۰. برای کانال‌های کم‌فعال NULL است، نه صفر.",
    )
    avg_views_old = models.FloatField(
        "میانگین بازدید سه پست قدیمی",
        null=True,
        blank=True,
        help_text="فقط وقتی هر سه پست قدیمی موجود باشند مقدار دارد.",
    )
    status = models.CharField(
        "وضعیت",
        max_length=16,
        choices=Status.choices,
        blank=True,
    )
    is_shop = models.BooleanField(
        "فروشنده",
        default=False,
        help_text="در یکی از دسته‌های تجاری با امتیاز حداقل ۶ قرار گرفته است.",
    )

    # Import metadata (stage 4).
    extracted_at = models.DateTimeField(
        "زمان استخراج",
        null=True,
        blank=True,
        help_text="از ستون «زمان استخراج»؛ برای تشخیص ردیف قدیمی‌تر هنگام آپدیت.",
    )
    result_type = models.CharField("نوع نتیجه", max_length=64, blank=True)
    note = models.TextField("توضیحات", blank=True)

    # Populated in stage 3 (normalization).
    name_norm = models.CharField("نام نرمال‌شده", max_length=255, blank=True)
    bio_norm = models.TextField("بیوی نرمال‌شده", blank=True)

    class Meta:
        verbose_name = "کانال"
        verbose_name_plural = "کانال‌ها"
        indexes = [
            models.Index(fields=["members"], name="ch_members_idx"),
            models.Index(fields=["view_percent"], name="ch_view_percent_idx"),
            models.Index(fields=["view_rate"], name="ch_view_rate_idx"),
            models.Index(fields=["status"], name="ch_status_idx"),
            models.Index(fields=["name_norm"], name="ch_name_norm_idx"),
            models.Index(fields=["bio_norm"], name="ch_bio_norm_idx"),
            models.Index(fields=["is_shop"], name="ch_is_shop_idx"),
            # Stage 6: combined filters used by the channel list.
            models.Index(fields=["status", "members"], name="ch_status_members_idx"),
            models.Index(
                fields=["status", "view_percent"], name="ch_status_view_idx"
            ),
            models.Index(fields=["is_shop", "status"], name="ch_shop_status_idx"),
        ]

    def __str__(self):
        return self.name or self.channel_id


class Post(models.Model):
    """One extracted post slot of a channel.

    The CSV holds two sets of up to three posts (latest and older than 24h).
    The same post id can appear in both sets, so ``kind`` is part of the key.
    """

    class Kind(models.TextChoices):
        LATEST = "latest", "آخر"
        OLDER = "older", "قدیمی‌تر"
        OTHER = "other", "دیگر"

    channel = models.ForeignKey(
        Channel,
        on_delete=models.CASCADE,
        related_name="posts",
        verbose_name="کانال",
    )
    post_id = models.CharField("شناسه پست", max_length=64)
    text = models.TextField("متن", blank=True)
    text_norm = models.TextField("متن نرمال‌شده", blank=True)
    views = models.PositiveIntegerField("بازدید", default=0)
    published_at = models.DateTimeField("زمان انتشار", null=True, blank=True)
    is_forwarded = models.BooleanField("فورواردی", default=False)
    kind = models.CharField("نوع", max_length=8, choices=Kind.choices)
    position = models.PositiveIntegerField(
        "ترتیب در گروه",
        null=True,
        blank=True,
        help_text="شماره ستون در همان گروه پست (۱، ۲، ۳، ...).",
    )

    class Meta:
        verbose_name = "پست"
        verbose_name_plural = "پست‌ها"
        constraints = [
            models.UniqueConstraint(
                fields=["channel", "post_id", "kind"],
                name="post_channel_kind_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["text_norm"], name="pt_text_norm_idx"),
            models.Index(
                fields=["channel", "kind", "position"],
                name="pt_channel_kind_pos_idx",
            ),
        ]

    def __str__(self):
        return f"{self.channel.channel_id} #{self.post_id}"


class AdminHandle(models.Model):
    """A normalized admin handle on one platform.

    The handle is stored without ``@`` and is unique per platform. The old
    ``channels`` many-to-many field is kept for compatibility, but the real
    relation (with confidence, source and context) is :class:`ChannelAdmin`.
    """

    class Platform(models.TextChoices):
        TELEGRAM = "telegram", "تلگرام"
        EITAA = "eitaa", "ایتا"
        BALE = "bale", "بله"
        RUBIKA = "rubika", "روبیکا"
        INSTAGRAM = "instagram", "اینستاگرام"

    class Status(models.TextChoices):
        SUSPECTED = "suspected", "مشکوک"
        CONFIRMED = "confirmed", "تأییدشده"
        REJECTED = "rejected", "ردشده"

    handle = models.CharField("آیدی", max_length=32)
    platform = models.CharField(
        "پلتفرم",
        max_length=16,
        choices=Platform.choices,
        default=Platform.TELEGRAM,
    )
    status = models.CharField(
        "وضعیت",
        max_length=16,
        choices=Status.choices,
        default=Status.SUSPECTED,
    )
    is_bot = models.BooleanField(
        "ربات",
        default=False,
        help_text="آیدی‌هایی که به bot ختم می‌شوند به‌صورت پیش‌فرض از تحلیل حذف می‌شوند.",
    )
    channels = models.ManyToManyField(
        Channel,
        related_name="admin_handles",
        blank=True,
        verbose_name="کانال‌ها",
    )

    class Meta:
        verbose_name = "ادمین"
        verbose_name_plural = "ادمین‌ها"
        constraints = [
            models.UniqueConstraint(
                fields=["platform", "handle"],
                name="admin_platform_handle_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["platform", "status"], name="admin_platform_status_idx"),
            models.Index(fields=["status"], name="admin_status_idx"),
        ]

    def __str__(self):
        return f"{self.handle} ({self.get_platform_display()})"


class ChannelAdmin(models.Model):
    """Explicit relation between a channel and an admin handle."""

    class Source(models.TextChoices):
        BIO = "bio", "بیو"
        POSTS = "posts", "پست‌ها"
        MANUAL = "manual", "دستی"

    class Confidence(models.TextChoices):
        LIKELY = "likely", "محتمل"
        SUSPECTED = "suspected", "مشکوک"
        UNLIKELY = "unlikely", "نامحتمل"

    class Status(models.TextChoices):
        SUSPECTED = "suspected", "مشکوک"
        CONFIRMED = "confirmed", "تأییدشده"
        REJECTED = "rejected", "ردشده"

    channel = models.ForeignKey(
        Channel,
        on_delete=models.CASCADE,
        related_name="channel_admins",
        verbose_name="کانال",
    )
    admin = models.ForeignKey(
        AdminHandle,
        on_delete=models.CASCADE,
        related_name="channel_links",
        verbose_name="ادمین",
    )
    platform = models.CharField(
        "پلتفرم",
        max_length=16,
        choices=AdminHandle.Platform.choices,
        default=AdminHandle.Platform.TELEGRAM,
    )
    source = models.CharField(
        "منبع",
        max_length=10,
        choices=Source.choices,
        default=Source.BIO,
    )
    confidence = models.CharField(
        "اطمینان",
        max_length=12,
        choices=Confidence.choices,
        default=Confidence.SUSPECTED,
    )
    status = models.CharField(
        "وضعیت",
        max_length=16,
        choices=Status.choices,
        default=Status.SUSPECTED,
    )
    context = models.TextField("متن زمینه", blank=True)

    class Meta:
        verbose_name = "ادمین کانال"
        verbose_name_plural = "ادمین‌های کانال"
        constraints = [
            models.UniqueConstraint(
                fields=["channel", "admin"],
                name="channel_admin_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["admin", "status"], name="ca_admin_status_idx"),
            models.Index(fields=["channel", "status"], name="ca_channel_status_idx"),
            models.Index(fields=["platform", "status"], name="ca_platform_status_idx"),
        ]

    def __str__(self):
        return f"{self.channel.channel_id} → {self.admin.handle}"


class AdminBlocklist(models.Model):
    """A handle pattern that must never be treated as an admin."""

    class MatchType(models.TextChoices):
        EXACT = "exact", "دقیق"
        CONTAINS = "contains", "شامل"

    pattern = models.CharField("الگو", max_length=64)
    match_type = models.CharField(
        "نوع تطبیق",
        max_length=8,
        choices=MatchType.choices,
        default=MatchType.EXACT,
    )
    description = models.CharField("توضیح", max_length=255, blank=True)
    created_at = models.DateTimeField("زمان ایجاد", auto_now_add=True)

    class Meta:
        verbose_name = "آیدی مسدود"
        verbose_name_plural = "فهرست مسدود"
        constraints = [
            models.UniqueConstraint(
                fields=["pattern", "match_type"],
                name="admin_blocklist_pattern_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["match_type"], name="admin_block_type_idx"),
        ]

    def __str__(self):
        return f"{self.pattern} ({self.get_match_type_display()})"


class SavedFilter(models.Model):
    """A named filter definition for the channel list (built in a later stage)."""

    name = models.CharField("نام", max_length=120)
    filters = models.JSONField("فیلترها", default=dict)

    class Meta:
        verbose_name = "فیلتر ذخیره‌شده"
        verbose_name_plural = "فیلترهای ذخیره‌شده"

    def __str__(self):
        return self.name
