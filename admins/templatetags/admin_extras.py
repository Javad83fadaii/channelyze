"""Small query-string helpers for server-side sorting and pagination."""

from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def query_replace(context, **kwargs):
    request = context.get("request")
    params = request.GET.copy() if request else {}
    if hasattr(params, "copy"):
        params = params.copy()
    else:
        params = {}
    for key, value in kwargs.items():
        if value is None or value == "":
            params.pop(key, None)
        else:
            params[key] = value
    return params.urlencode()
