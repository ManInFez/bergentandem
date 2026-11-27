"""SMS sending through the Nexmo (Vonage) REST API, plus phone number formatting."""

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.utils import timezone

from ..models import SentSmsMessage, SentSmsMessagePart

logger = logging.getLogger(__name__)

REST_URL = "https://rest.nexmo.com"
API_URL = "https://api.nexmo.com"


def _nexmo_enabled():
    return settings.NEXMO_ENABLE and settings.NEXMO_API_KEY and settings.NEXMO_API_SECRET


def _nexmo_get(url, params):
    query = urllib.parse.urlencode(
        {"api_key": settings.NEXMO_API_KEY, "api_secret": settings.NEXMO_API_SECRET, **params}
    )
    with urllib.request.urlopen(f"{url}?{query}", timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def _format_phone_number_locally(phone_number, country_code="NO"):
    raw = (phone_number or "").strip()
    if not raw:
        return None
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+"):
        pass
    elif digits.startswith("00"):
        digits = digits[2:]
    elif country_code == "NO" and len(digits) == 8:
        digits = "47" + digits
    if not 8 <= len(digits) <= 15:
        return None
    return digits


def format_phone_number(phone_number, country_code="NO"):
    """Return the number in international format without '+' (e.g. 4712345678), or None if invalid."""
    if not phone_number or not phone_number.strip():
        return None
    if _nexmo_enabled():
        try:
            result = _nexmo_get(
                f"{API_URL}/number/format/json", {"number": phone_number, "country": country_code}
            )
            if int(result.get("status", -1)) != 0:
                return None
            return result.get("international_format_number")
        except (urllib.error.URLError, ValueError, TimeoutError) as ex:
            logger.warning("Nexmo phone formatting failed, falling back to local formatting: %s", ex)
    return _format_phone_number_locally(phone_number, country_code)


def send_sms(recipient, message_text, booking=None, sender=None):
    """Send an SMS and store it (and the gateway status of each part) in the database."""
    if not recipient:
        return None
    from .content import get_content

    message = SentSmsMessage.objects.create(
        booking=booking, recipient_number=recipient, message_text=message_text
    )
    if not _nexmo_enabled():
        logger.info("SMS disabled, would have sent to %s: %s", recipient, message_text)
        return message

    sender = sender or get_content("en").get("clubnameshort", "Tandem")
    try:
        result = _nexmo_get(f"{REST_URL}/sms/json", {"from": sender, "to": recipient, "text": message_text})
    except (urllib.error.URLError, ValueError, TimeoutError) as ex:
        logger.error("Unable to send SMS to %s: %s", recipient, ex)
        SentSmsMessagePart.objects.create(message=message, status_code="error", status_text=str(ex))
        return message

    for part in result.get("messages", []):
        SentSmsMessagePart.objects.create(
            message=message,
            gateway_message_id=part.get("message-id", ""),
            status_code=str(part.get("status", "")),
            status_text=part.get("error-text", ""),
        )
    return message


def handle_delivery_report(message_id, status, err_code):
    part = SentSmsMessagePart.objects.filter(gateway_message_id=message_id).first()
    if part is None or not message_id:
        return False
    part.delivery_report_date = timezone.now()
    part.delivery_report_status = status or ""
    part.delivery_report_error_code = err_code or ""
    part.save()
    return True
