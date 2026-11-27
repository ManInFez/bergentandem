import re

from django.conf import settings

from .services.content import normalize_language

LANGUAGE_COOKIE = "site_lang"
_PREFIX = re.compile(r"^/(no|en)(?=/|$)", re.IGNORECASE)


class LanguagePrefixMiddleware:
    """Supports the original ``/NO/...`` and ``/EN/...`` URLs.

    The language prefix is stripped before URL resolution and remembered in a cookie, so
    internal links do not need to carry the language.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        match = _PREFIX.match(request.path_info)
        chosen = None
        if match:
            chosen = match.group(1).lower()
            request.path_info = request.path_info[match.end():] or "/"
        request.site_lang = normalize_language(
            chosen or request.COOKIES.get(LANGUAGE_COOKIE) or settings.DEFAULT_SITE_LANGUAGE
        )
        response = self.get_response(request)
        if chosen and request.COOKIES.get(LANGUAGE_COOKIE) != chosen:
            response.set_cookie(LANGUAGE_COOKIE, chosen, max_age=365 * 24 * 3600, samesite="Lax")
        return response
