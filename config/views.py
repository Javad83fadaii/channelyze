"""Project-level views: home redirect, health check and Persian error pages."""

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache


@never_cache
def home_redirect(request):
    """The dashboard was removed in the delivery stage; go to the channel list."""
    return redirect("channels:list")


@never_cache
def healthz(request):
    """Tiny marker the launcher uses to detect an already-running instance."""
    return JsonResponse(
        {"app": "channel-panel", "version": settings.PANEL_VERSION}
    )


def page_not_found(request, exception):
    return render(request, "404.html", status=404)


def server_error(request):
    return render(request, "500.html", status=500)
