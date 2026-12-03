"""Template context shared by every page."""

from django.conf import settings


def panel_info(request):
    """Expose panel metadata to all templates."""
    return {
        "panel_name": settings.PANEL_NAME,
        "panel_version": settings.PANEL_VERSION,
    }
