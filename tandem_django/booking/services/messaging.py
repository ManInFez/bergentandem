"""Notifications (SMS and e-mail) to passengers, pilots and the booking coordinator."""

from urllib.parse import quote_plus

from django.conf import settings
from django.db.models import Q
from django.urls import reverse

from ..models import TIME_SLOTS, User
from .booking_service import add_event
from .content import get_content
from .formatting import as_phone_number
from .mail import send_mail
from .sms import send_sms


def _content():
    return get_content("en")


def _coordinator():
    return settings.BOOKING_COORDINATOR


def _booking_url(booking):
    base = getattr(settings, "SITE_URL", "") or "https://" + _content().get("url", "").split("/")[0]
    return base.rstrip("/") + reverse("booking_details", args=[booking.id])


def _calendar_url(booking):
    start = TIME_SLOTS[booking.time_slot].replace(":", "")
    end_hour = int(TIME_SLOTS[booking.time_slot][:2]) + 2
    day = booking.booking_date.strftime("%Y%m%d")
    dates = f"{day}T{start}00/{day}T{end_hour:02d}0000"
    details = f"{booking.passenger_name}\n{booking.passenger_phone}\n{booking.passenger_email}"
    return (
        "https://www.google.com/calendar/render?action=TEMPLATE"
        f"&text=Tandem+{quote_plus(booking.passenger_name)}&dates={dates}&ctz=Europe/Oslo"
        f"&details={quote_plus(details)}"
    )


def _passenger_summary(booking):
    return (
        f"{booking.passenger_name}, {booking.passenger_email}, "
        f"{as_phone_number(booking.passenger_phone)}, {booking.comment}"
    )


def _signature(name=None):
    return f"{name or _coordinator()['name']}\nTandem Coordinator\n{_content()['clubname']}"


def _notify_pilot_of_flight(pilot, booking, intro):
    if pilot.sms_notification:
        send_sms(pilot.phone_number,
                 f"You have a new flight on {booking.date_string}: {_passenger_summary(booking)}.", booking)
    if pilot.email_notification:
        body = f"""Hi {pilot.name},

{intro}
Date:            {booking.date_string}.
Passenger Name:  {booking.passenger_name},
Passenger Phone: {as_phone_number(booking.passenger_phone)},
Passenger Weight: {booking.passenger_weight or 'not specified'}
Passenger Email: {booking.passenger_email or 'not specified'}
Comments:
{booking.comment}

Booking Url: {_booking_url(booking)}

Add to google calendar: {_calendar_url(booking)}

fly safe!
Tandem Coordinator
"""
        send_mail(pilot.email, f"New flight on {booking.date_string}", body)


def send_new_booking_message(primary, additional, notify_passenger, notify_pilot):
    all_bookings = [primary, *additional]
    date_string = primary.date_string
    coordinator = _coordinator()

    for booking in all_bookings:
        pilot = booking.assigned_pilot
        if pilot is not None:
            add_event(booking, None, f"Assigned to {pilot.name} ({as_phone_number(pilot.phone_number)})")
            if notify_pilot:
                _notify_pilot_of_flight(pilot, booking, "You have been assigned a new flight:")
            send_sms(coordinator["phone_number"],
                     f"New flight on {date_string} assigned to {pilot.name}, {booking.comment}", booking)
        else:
            add_event(booking, None,
                      f"No pilots available, sent message to tandem coordinator {coordinator['name']} "
                      f"({as_phone_number(coordinator['phone_number'])})")
            message = f"Available flight on {date_string}: {_passenger_summary(booking)}"
            for user in User.objects.filter(Q(is_pilot=True) | Q(is_admin=True), is_active=True):
                send_mail(user.email, f"Available flight on {date_string}", message)
            send_sms(coordinator["phone_number"],
                     f"Please find a pilot on {date_string}: {_passenger_summary(booking)}", booking)

    if not notify_passenger:
        return

    count = len(all_bookings)
    all_assigned = all(b.assigned_pilot is not None for b in all_bookings)
    if all_assigned:
        pilot = primary.assigned_pilot
        contact = f"{pilot.name} ({as_phone_number(pilot.phone_number)})"
        sms_text = (
            f"Awesome! Your {count} tandem flights on {date_string} are confirmed. You will be contacted by "
            f"{contact} to coordinate your flights"
            if additional
            else f"Awesome! Your tandem flight on {date_string} is confirmed. You will be contacted by "
            f"{contact} to coordinate the details."
        )
    else:
        sms_text = (
            f"Awesome! We will try to find {count} pilots who can take you flying on {date_string}. "
            if additional
            else f"Awesome! We will try to find a pilot who can take you flying on {date_string}."
        )

    if primary.passenger_phone:
        send_sms(primary.passenger_phone, sms_text, primary)
        add_event(primary, None, f"Sent confirmation sms message to {primary.passenger_name} "
                                 f"({as_phone_number(primary.passenger_phone)})")

    if primary.passenger_email:
        club = _content()["clubname"]
        if all_assigned:
            pilot = primary.assigned_pilot
            pilot_text = (
                f"\nYour assigned instructor is {pilot.name} ({as_phone_number(pilot.phone_number)}, "
                f"{pilot.email}), feel free to\ncontact them about any questions you have regarding your flight.\n"
            )
            body = f"""Hi {primary.passenger_name},

Thank you for booking a tandem flight with {club} on {date_string}. Your booking
has been confirmed. One of our instructors will contact you to organize the details
of when and where you will meet a few days in advance of your flight.
{pilot_text}
Kind regards,
{_signature()}"""
        else:
            body = f"""Hi {primary.passenger_name},

Thank you for booking a tandem flight with {club} on {date_string}. We currently do not have
enough available pilots at the given date. We will try to organize pilots as soon as possible, but we might
have to reschedule or cancel if no pilots become available.

Kind regards,
{_signature()}"""
        send_mail(primary.passenger_email, f"Tandem flight on {date_string}", body)
        add_event(primary, None,
                  f"Sent confirmation mail to {primary.passenger_name} ({primary.passenger_email})")


def send_missing_pilot_message(booking):
    coordinator = _coordinator()
    contact = _content().get("contact", {})
    date_string = booking.date_string
    send_sms(coordinator["phone_number"],
             f"Please find a pilot on {date_string}: {_passenger_summary(booking)}", booking)
    if booking.passenger_phone:
        send_sms(
            booking.passenger_phone,
            f"We're working on finding an instructor for your flight on {date_string}. You will be contacted "
            f"with the name and number of the new instructor. If you have any questions, you can contact the "
            f"tandem booking coordinator, {coordinator['name']} on ({as_phone_number(coordinator['phone_number'])})",
            booking,
        )
    if booking.passenger_email:
        body = f"""Hi {booking.passenger_name},

Your booking on {date_string} has been updated.

We're working on finding a new instructor for your flight on {date_string}.
You will be contacted with the name and number of the new instructor. If you
have any questions, please contact the tandem booking coordinator on ({contact.get('phone')} or {contact.get('email')})

kind regards,
{_signature()}
"""
        send_mail(booking.passenger_email, f"Tandem flight on {date_string}", body)


def send_new_pilot_message(booking, notify_passenger):
    pilot = booking.assigned_pilot
    _notify_pilot_of_flight(pilot, booking, "You have been assigned a flight:")
    if not notify_passenger:
        return
    date_string = booking.date_string
    if booking.passenger_phone:
        send_sms(
            booking.passenger_phone,
            f"Your flight on {date_string} has been assigned a new pilot. You will be contacted by "
            f"{pilot.name} ({as_phone_number(pilot.phone_number)}) shortly.",
            booking,
        )
    if booking.passenger_email:
        body = f"""Hi {booking.passenger_name},

Your booking on {date_string} has been updated. You have been assigned a new instructor.

Your new instructor for {date_string} is {pilot.name} ({as_phone_number(pilot.phone_number)}, {pilot.email}).

kind regards,
{_signature()}
"""
        send_mail(booking.passenger_email, f"Tandem flight on {date_string}", body)


def send_pilot_unassigned_message(booking, previous_pilot):
    date_string = booking.date_string
    if previous_pilot.sms_notification:
        send_sms(previous_pilot.phone_number,
                 f"Your booking on {date_string} has been reassigned to another pilot", booking)
    if previous_pilot.email_notification:
        body = f"""Hi {previous_pilot.name},

Your flight on {date_string} has been assigned to another pilot.

Booking Url: {_booking_url(booking)}

fly safe!
Tandem Coordinator
"""
        send_mail(previous_pilot.email, f"Booking on {date_string} reassigned", body)


def _sender_text(sender):
    return f"{sender.name} ({as_phone_number(sender.phone_number)}, {sender.email})"


def send_cancel_message(cancel_message, booking, sender):
    date_string = booking.date_string
    text = f"Unfortunately, your flight on {date_string} has been canceled due to {cancel_message}"
    if booking.passenger_phone:
        send_sms(booking.passenger_phone, text, booking)
    if booking.passenger_email:
        body = f"""Hi {booking.passenger_name},

Your booking on {date_string} has been updated. {_sender_text(sender)} has sent you a new message:

{text}

kind regards,
{_signature()}
"""
        send_mail(booking.passenger_email, f"Tandem flight on {date_string}", body)


def send_booking_information_message(message, booking, sender):
    date_string = booking.date_string
    if booking.passenger_phone:
        send_sms(booking.passenger_phone, message, booking)
    if booking.passenger_email:
        body = f"""Hi {booking.passenger_name},

Your booking on {date_string} has been updated. {_sender_text(sender)} has sent you a new message:

{message}

kind regards,
{_signature(_content().get('contact', {}).get('person'))}
"""
        send_mail(booking.passenger_email, f"Tandem flight on {date_string}", body)
