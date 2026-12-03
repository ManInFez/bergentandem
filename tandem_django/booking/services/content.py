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
        content = json.load(f)
    _apply_fees(content)
    return content


def _apply_fees(content):
    """Fill in the configured prices so they are not hard-coded in the content files."""
    coordinator = settings.BOOKING_COORDINATOR
    fees = {"passenger_fee": coordinator["default_passenger_fee"], "video_fee": coordinator["video_fee"]}

    info = content.get("booking", {}).get("info", {})
    if "price" in info:
        info["price"]["value"] = fees["passenger_fee"]
    if "video" in info:
        info["video"]["value"] = fees["video_fee"]

    for faq in content.get("FAQ", {}).get("questions", []):
        for key in ("Q", "A"):
            text = faq.get(key, "")
            for name, value in fees.items():
                text = text.replace("{" + name + "}", str(value))
            faq[key] = text


def link_url_name(link):
    return LINK_URL_NAMES.get((link.get("controller"), link.get("action")), "home")
