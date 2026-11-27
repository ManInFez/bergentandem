"""Localized page content loaded from the JSON files in ``booking/content``."""

import json
from functools import lru_cache
from pathlib import Path

from django.conf import settings

CONTENT_DIR = Path(__file__).resolve().parent.parent / "content"
LANGUAGES = ("no", "en")

# Maps the "controller/action" pairs used in the content files to URL names.
LINK_URL_NAMES = {
    ("Booking", "Index"): "booking",
    ("Home", "Index"): "home",
    ("Home", "Faq"): "faq",
    ("Home", "Contact"): "contact",
}


def normalize_language(lang):
    lang = (lang or "").lower()
    return lang if lang in LANGUAGES else settings.DEFAULT_SITE_LANGUAGE


@lru_cache(maxsize=None)
def get_content(lang):
    lang = normalize_language(lang)
    path = CONTENT_DIR / f"{settings.SITE_CONTENT}-{lang}.json"
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def link_url_name(link):
    return LINK_URL_NAMES.get((link.get("controller"), link.get("action")), "home")
