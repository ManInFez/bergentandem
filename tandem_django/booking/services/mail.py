import logging

from django.core.mail import send_mail as django_send_mail

logger = logging.getLogger(__name__)


def send_mail(recipient, subject, body):
    if not recipient:
        return
    try:
        django_send_mail(subject, body, None, [recipient])
    except Exception:  # noqa: BLE001 - a failing mail server must never break a booking
        logger.exception("Unable to send mail to %s", recipient)
