"""Project-level placeholder pages (dashboard and admins).

Stage 1 only renders empty pages; real data arrives in later stages.
"""

from django.shortcuts import render


def dashboard(request):
    return render(
        request,
        "dashboard.html",
        {
            "page_title": "داشبورد",
            "page_subtitle": "نمای کلی وضعیت کانال‌ها",
            "active_nav": "dashboard",
        },
    )


def admins(request):
    return render(
        request,
        "admins.html",
        {
            "page_title": "ادمین‌ها",
            "page_subtitle": "مدیران کانال‌های ثبت‌شده",
            "active_nav": "admins",
        },
    )


def page_not_found(request, exception):
    return render(request, "404.html", status=404)


def server_error(request):
    return render(request, "500.html", status=500)
