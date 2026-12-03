from django.apps import AppConfig


class CategoriesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "categories"
    verbose_name = "دسته‌ها و کلیدواژه‌ها"

    def ready(self):
        # Registering here keeps imports side-effect free during app loading.
        from . import signals  # noqa: F401
