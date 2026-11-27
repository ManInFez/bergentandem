from django.urls import reverse

from .services.content import get_content, link_url_name


def site_content(request):
    lang = getattr(request, "site_lang", None)
    content = get_content(lang)
    header_links = [
        {"name": link.get("name", ""), "url": reverse(link_url_name(link))} for link in content.get("header", [])
    ]
    return {"content": content, "site_lang": lang, "header_links": header_links}
