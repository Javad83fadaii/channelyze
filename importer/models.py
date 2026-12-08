"""Background import jobs shown on the importer page."""

from django.db import models


class ImportJob(models.Model):
    """One preview or real import run.

    The counters are updated by the background thread after every batch, so the
    page can poll this row without touching the imported data.
    """

    class Mode(models.TextChoices):
        UPSERT = "upsert", "افزودن/آپدیت"
        REPLACE = "replace", "حذف همه و ایمپورت مجدد"

    class Status(models.TextChoices):
        PENDING = "pending", "در صف"
        RUNNING = "running", "در حال اجرا"
        DONE = "done", "پایان یافته"
        FAILED = "failed", "خطا"

    file_path = models.TextField("مسیر فایل")
    file_name = models.CharField("نام فایل", max_length=255)
    data_type = models.CharField(
        "نوع داده",
        max_length=16,
        choices=[("channels", "کانال‌ها"), ("keywords", "کلیدواژه‌ها")],
        default="channels",
    )
    mode = models.CharField("حالت", max_length=10, choices=Mode.choices, default=Mode.UPSERT)
    is_preview = models.BooleanField("پیش‌نمایش", default=False)
    status = models.CharField(
        "وضعیت", max_length=10, choices=Status.choices, default=Status.PENDING
    )
    progress = models.PositiveSmallIntegerField("پیشرفت (درصد)", default=0)

    mapping = models.JSONField("نگاشت ستون‌ها", default=dict, blank=True)
    source_spec = models.JSONField("مشخصات فایل", default=dict, blank=True)
    mapping_name = models.CharField("نام قالب نگاشت", max_length=120, blank=True)

    total_rows = models.PositiveIntegerField("کل ردیف‌ها", default=0)
    created = models.PositiveIntegerField("کانال جدید", default=0)
    updated = models.PositiveIntegerField("کانال آپدیت‌شده", default=0)
    skipped_older = models.PositiveIntegerField("ردشده به‌خاطر قدیمی‌بودن", default=0)
    rejected = models.PositiveIntegerField("ردیف خراب", default=0)
    posts_created = models.PositiveIntegerField("پست نوشته‌شده", default=0)

    summary = models.JSONField("خلاصه", default=dict, blank=True)
    errors_file = models.TextField("فایل خطاها", blank=True)
    error = models.TextField("خطای اجرا", blank=True)

    started_at = models.DateTimeField("زمان شروع", null=True, blank=True)
    finished_at = models.DateTimeField("زمان پایان", null=True, blank=True)
    created_at = models.DateTimeField("زمان ساخت", auto_now_add=True)

    class Meta:
        verbose_name = "کار ایمپورت"
        verbose_name_plural = "کارهای ایمپورت"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status"], name="imp_status_idx"),
        ]

    def __str__(self):
        kind = "پیش‌نمایش" if self.is_preview else "ایمپورت"
        return f"{kind} {self.file_name} ({self.get_status_display()})"

    @property
    def is_finished(self) -> bool:
        return self.status in {self.Status.DONE, self.Status.FAILED}


class MappingTemplate(models.Model):
    """A saved column mapping for files with the same (or similar) headers."""

    name = models.CharField("نام قالب", max_length=120, unique=True)
    data_type = models.CharField(
        "نوع داده",
        max_length=16,
        choices=[("channels", "کانال‌ها"), ("keywords", "کلیدواژه‌ها")],
        default="channels",
    )
    mapping = models.JSONField("نگاشت", default=dict)
    headers = models.JSONField("هدرها", default=list, blank=True)
    header_fingerprint = models.CharField(
        "اثرانگشت هدرها", max_length=40, blank=True, db_index=True
    )
    created_at = models.DateTimeField("زمان ساخت", auto_now_add=True)
    updated_at = models.DateTimeField("زمان ویرایش", auto_now=True)

    class Meta:
        verbose_name = "قالب نگاشت"
        verbose_name_plural = "قالب‌های نگاشت"
        ordering = ["-updated_at", "name"]

    def __str__(self):
        return self.name
