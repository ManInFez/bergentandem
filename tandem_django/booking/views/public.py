import logging
from datetime import date as date_cls, timedelta

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET

from ..forms import ContactInfoForm
from ..models import TIME_SLOTS, Booking
from ..services import messaging
from ..services.booking_service import assign_new_pilots, booking_calendar
from ..services.formatting import as_phone_number
from ..services.sms import handle_delivery_report

logger = logging.getLogger(__name__)

MAX_PASSENGERS = 20


def home(request):
    if request.user.is_authenticated and request.user.is_validated:
        return redirect("overview")
    return render(request, "booking/home.html", {"css_class": "home"})


def faq(request):
    return render(request, "booking/faq.html")


def contact(request):
    return render(request, "booking/contact.html", {"css_class": "contact"})


def _parse_passengers(post):
    names = post.getlist("passenger_name")
    weights = post.getlist("passenger_weight")
    passengers, errors = [], []
    for name, weight in zip(names, weights):
        name, weight = name.strip(), weight.strip()
        if not name and not weight:
            continue
        if not name:
            errors.append("Please enter the name of each passenger")
        try:
            weight_value = int(weight)
            if not 1 <= weight_value <= 300:
                raise ValueError
        except ValueError:
            weight_value = None
            errors.append("Please enter the weight of each passenger")
        passengers.append({"name": name, "weight": weight_value if weight_value is not None else weight})
    if not passengers:
        errors.append("Please enter the name of each passenger")
    if len(passengers) > MAX_PASSENGERS:
        errors.append(f"A booking can have at most {MAX_PASSENGERS} passengers")
    return passengers, sorted(set(errors))


def _parse_date(value):
    try:
        return date_cls.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _parse_slot(value):
    try:
        slot = int(value)
    except (TypeError, ValueError):
        return None
    return slot if 0 <= slot < len(TIME_SLOTS) else None


def booking(request):
    today = timezone.localdate()
    context = {"css_class": "booking", "stage": 0, "passengers": [{"name": "", "weight": ""}], "errors": []}
    if request.method != "POST":
        return render(request, "booking/booking.html", context)

    post = request.POST
    stage = _parse_slot(post.get("stage")) or 0
    action = post.get("action", "next")
    passengers, passenger_errors = _parse_passengers(post)
    selected_date = _parse_date(post.get("date"))
    selected_slot = _parse_slot(post.get("time_slot"))
    month = _parse_date(post.get("month")) or selected_date or today
    errors = []

    if action == "back":
        target = max(stage - 1, 0)
    elif action in ("prev_month", "next_month"):
        target = 1
    else:
        target = stage + 1

    if target >= 1 and passenger_errors:
        errors, target = passenger_errors, 0
    if target >= 2 and stage == 1:
        if selected_date is None:
            errors.append("Please select a valid date")
            target = 1
        elif selected_date < today:
            errors.append("Please select a date in the future")
            target = 1
        elif selected_slot is None:
            errors.append("Please select a time slot")
            target = 1
    contact_form = ContactInfoForm(post) if stage == 2 else ContactInfoForm()
    if target == 3:
        if contact_form.is_valid():
            try:
                _create_bookings(passengers, selected_date, selected_slot, contact_form.cleaned_data)
                return redirect("booking_confirm")
            except Exception:  # noqa: BLE001
                logger.exception("Error creating booking")
                coordinator = settings.BOOKING_COORDINATOR
                errors.append(
                    "An unexpected error occured during booking, please contact the booking coordinator, "
                    f"{coordinator['name']}, on {as_phone_number(coordinator['phone_number'])}"
                )
        else:
            errors.extend(e for field_errors in contact_form.errors.values() for e in field_errors)
        target = 2

    if target == 1:
        if action == "prev_month":
            month = (month.replace(day=1) - timedelta(days=1)).replace(day=1)
        elif action == "next_month":
            month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
        if month.replace(day=1) < today.replace(day=1):
            month = today
        grid, days = booking_calendar(month, [p["weight"] for p in passengers], today)
        context.update(
            grid=grid,
            weeks=[days[i : i + 7] for i in range(0, len(days), 7)],
            month_name=f"{request_content_months(request)[grid.month_start.month - 1]} {grid.month_start.year}",
        )
        month = grid.month_start

    context.update(
        stage=target,
        passengers=passengers or context["passengers"],
        errors=errors,
        selected_date=selected_date,
        selected_slot=selected_slot,
        selected_slot_label=TIME_SLOTS[selected_slot] if selected_slot is not None else None,
        month=month,
        contact_form=contact_form,
        time_slots=list(enumerate(TIME_SLOTS)),
    )
    return render(request, "booking/booking.html", context)


def request_content_months(request):
    from ..services.content import get_content

    return get_content(request.site_lang)["booking"]["calender"]["months"]


def _create_bookings(passengers, booking_date, time_slot, contact):
    fee = settings.BOOKING_COORDINATOR["default_passenger_fee"]
    count = len(passengers)
    with transaction.atomic():
        bookings = []
        for index, passenger in enumerate(passengers, start=1):
            comment_parts = [contact.get("comment", "").strip(), f"Contact person: {contact['name']}"]
            if count > 1:
                comment_parts.append(f"booking {index}/{count}")
            bookings.append(
                Booking.objects.create(
                    booking_date=booking_date,
                    time_slot=time_slot,
                    primary_booking=bookings[0] if bookings else None,
                    passenger_name=passenger["name"],
                    passenger_weight=passenger["weight"],
                    passenger_email=contact.get("email", ""),
                    passenger_phone=contact["phone_number"],
                    passenger_fee=fee,
                    comment=", ".join(p for p in comment_parts if p),
                )
            )
        assign_new_pilots(bookings)
    messaging.send_new_booking_message(bookings[0], bookings[1:], notify_passenger=True, notify_pilot=True)
    return bookings[0]


def booking_confirm(request):
    return render(request, "booking/confirm.html", {"css_class": "booking"})


@csrf_exempt
@require_GET
def delivery_report(request):
    """Webhook called by Nexmo with SMS delivery receipts."""
    handle_delivery_report(
        request.GET.get("messageId", ""), request.GET.get("status", ""), request.GET.get("err-code", "")
    )
    return HttpResponse("OK")
