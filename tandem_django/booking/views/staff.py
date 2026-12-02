"""Views for pilots and admins: overview, booking administration, availability and reports."""

import json
import logging
import os
import tempfile
from collections import Counter
from datetime import date as date_cls, timedelta

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.db.models import Count, Q
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from ..forms import (
    AddMessageForm,
    AssignPilotForm,
    CancelBookingForm,
    CompleteBookingForm,
    CreateBookingForm,
    DataImportForm,
    EditBookingForm,
    UserEditForm,
)
from ..models import TIME_SLOTS, Booking, PilotAvailability, User
from ..permissions import admin_required, can_edit_booking, validated_required
from ..services import messaging
from ..services.data_import import DataImporter, DataImportError, read_sqlite
from ..services.booking_service import (
    add_event,
    assign_new_pilot,
    find_available_pilots,
    month_grid,
    set_pilot,
    slot_overview,
)
from ..services.formatting import as_phone_number

logger = logging.getLogger(__name__)

MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July",
               "August", "September", "October", "November", "December"]


def _parse_date(value, default=None):
    try:
        return date_cls.fromisoformat(value)
    except (TypeError, ValueError):
        return default


def _deny_unless_editable(request, booking, action):
    if not can_edit_booking(request.user, booking):
        messages.error(request, f"Only admin or currently assigned pilot can {action}")
        return redirect("booking_details", booking.id)
    return None


# --- Overview -------------------------------------------------------------------------------


@validated_required
def overview(request):
    today = timezone.localdate()
    user = request.user
    active = Booking.objects.filter(canceled=False).select_related("assigned_pilot")
    missing = list(active.filter(booking_date__gte=today, assigned_pilot__isnull=True)
                   .order_by("booking_date", "time_slot", "date_registered"))
    missing_dates = {b.booking_date for b in missing}
    others = {}
    for b in active.filter(booking_date__in=missing_dates, assigned_pilot__isnull=False).order_by("time_slot"):
        others.setdefault(b.booking_date, []).append(b)
    missing_groups = []
    for b in missing:
        if not missing_groups or missing_groups[-1]["date"] != b.booking_date:
            missing_groups.append({"date": b.booking_date, "bookings": [], "others": others.get(b.booking_date, [])})
        missing_groups[-1]["bookings"].append(b)

    context = {"missing_groups": missing_groups}
    if user.is_pilot:
        mine = active.filter(assigned_pilot=user)
        context["upcoming"] = mine.filter(booking_date__gte=today).order_by("booking_date", "time_slot")
        context["recent"] = mine.filter(booking_date__lt=today).order_by("-booking_date", "time_slot")[:10]
    return render(request, "booking/staff/overview.html", context)


# --- Booking administration -------------------------------------------------------------------


@validated_required
def booking_list(request):
    qs = Booking.objects.select_related("assigned_pilot").order_by("-booking_date", "time_slot", "date_registered")
    pilot = None
    if request.GET.get("pilot"):
        pilot = get_object_or_404(User, pk=request.GET["pilot"])
        qs = qs.filter(assigned_pilot=pilot)
    cutoff = timezone.localdate() - timedelta(days=30)
    bookings = list(qs.filter(booking_date__gte=cutoff))
    if len(bookings) < 30:
        bookings = list(qs[:30])
    return render(request, "booking/staff/booking_list.html",
                  {"bookings": bookings, "pilot": pilot, "today": timezone.localdate()})


@validated_required
def booking_create(request):
    coordinator = settings.BOOKING_COORDINATOR
    clone = None
    if request.method == "POST":
        form = CreateBookingForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            try:
                with transaction.atomic():
                    primary = None
                    if data["primary_booking_id"]:
                        primary = Booking.objects.filter(pk=data["primary_booking_id"]).first()
                    booking = Booking.objects.create(
                        booking_date=data["booking_date"],
                        time_slot=data["time_slot"],
                        passenger_name=data["passenger_name"],
                        passenger_weight=data["passenger_weight"],
                        passenger_phone=data["passenger_phone"],
                        passenger_email=data["passenger_email"],
                        passenger_fee=data["passenger_fee"],
                        comment=data["comment"],
                        primary_booking=primary,
                    )
                    if data["pilot"]:
                        set_pilot(booking, data["pilot"])
                    else:
                        assign_new_pilot(booking)
                messaging.send_new_booking_message(booking, [], data["notify_passenger"], data["notify_pilot"])
                return redirect("booking_details", booking.id)
            except Exception:  # noqa: BLE001
                logger.exception("Error creating booking")
                form.add_error(None, "An unexpected error occured during booking, please contact the booking "
                                     f"coordinator, {coordinator['name']}, on {coordinator['phone_number']}")
    else:
        clone_id = request.GET.get("clone")
        if clone_id:
            clone = get_object_or_404(Booking, pk=clone_id)
            form = CreateBookingForm(initial={
                "booking_date": clone.booking_date,
                "time_slot": clone.time_slot,
                "passenger_name": f"{clone.passenger_name} +1",
                "passenger_weight": clone.passenger_weight,
                "passenger_phone": as_phone_number(clone.passenger_phone),
                "passenger_email": clone.passenger_email,
                "passenger_fee": int(clone.passenger_fee),
                "comment": clone.comment,
                "primary_booking_id": clone.id,
                "notify_passenger": False,
                "notify_pilot": True,
            })
        else:
            form = CreateBookingForm(initial={
                "booking_date": timezone.localdate(),
                "time_slot": 0,
                "passenger_fee": coordinator["default_passenger_fee"],
                "notify_passenger": True,
                "notify_pilot": True,
            })
    booking_date = _parse_date(str(form["booking_date"].value() or ""), timezone.localdate())
    try:
        time_slot = int(form["time_slot"].value() or 0)
    except (TypeError, ValueError):
        time_slot = 0
    return render(request, "booking/staff/booking_create.html", {
        "form": form,
        "clone": clone,
        "primary_booking_id": form["primary_booking_id"].value(),
        "available_pilots": find_available_pilots(booking_date, time_slot, include_unavailable=True),
        "selected_pilot": str(form["pilot"].value() or ""),
    })


@validated_required
def pilot_selector(request):
    booking_date = _parse_date(request.GET.get("date"), timezone.localdate())
    try:
        time_slot = int(request.GET.get("time_slot", 0))
    except ValueError:
        time_slot = 0
    return render(request, "booking/staff/_pilot_selector.html", {
        "available_pilots": find_available_pilots(booking_date, time_slot, include_unavailable=True),
        "field_name": request.GET.get("name", "pilot"),
        "empty_label": "Choose from available pilots",
        "selected_pilot": request.GET.get("selected", ""),
    })


@validated_required
def booking_details(request, pk):
    booking = get_object_or_404(
        Booking.objects.select_related("assigned_pilot", "primary_booking__assigned_pilot"), pk=pk
    )
    primary = booking.primary_booking
    return render(request, "booking/staff/booking_details.html", {
        "booking": booking,
        "editable": can_edit_booking(request.user, booking),
        "events": booking.events.select_related("user"),
        "additional_bookings": booking.additional_bookings.select_related("assigned_pilot"),
        "group_size": 1 + (primary.additional_bookings.count() if primary else booking.additional_bookings.count()),
        "message_form": AddMessageForm(),
    })


@validated_required
def booking_edit(request, pk):
    booking = get_object_or_404(Booking, pk=pk)
    denied = _deny_unless_editable(request, booking, "edit booking")
    if denied:
        return denied
    if request.method == "POST":
        form = EditBookingForm(request.POST, instance=booking)
        if form.is_valid():
            form.save()
            add_event(booking, request.user, "Booking details edited")
            return redirect("booking_details", booking.id)
    else:
        form = EditBookingForm(instance=booking, initial={
            "passenger_phone": as_phone_number(booking.passenger_phone),
            "passenger_fee": int(booking.passenger_fee),
        })
    return render(request, "booking/staff/booking_edit.html", {"form": form, "booking": booking})


@validated_required
def booking_cancel(request, pk):
    booking = get_object_or_404(Booking.objects.select_related("assigned_pilot"), pk=pk)
    denied = _deny_unless_editable(request, booking, "cancel booking")
    if denied:
        return denied
    form = CancelBookingForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        cancel_message = form.cleaned_data["cancel_message"].strip() or "- no cancel message"
        notify = form.cleaned_data["notify_passenger"]
        with transaction.atomic():
            booking.canceled = True
            booking.completed = False
            booking.save(update_fields=["canceled", "completed"])
            booking.booked_pilots.update(canceled=True)
        if notify:
            messaging.send_cancel_message(cancel_message, booking, request.user)
        add_event(booking, request.user,
                  f"Canceled due to {cancel_message} ({'notified' if notify else 'did not notify'} passenger)")
        return redirect("booking_details", booking.id)
    return render(request, "booking/staff/booking_cancel.html", {"form": form, "booking": booking})


@validated_required
def booking_assign_pilot(request, pk):
    booking = get_object_or_404(Booking.objects.select_related("assigned_pilot"), pk=pk)
    denied = _deny_unless_editable(request, booking, "assign new pilot")
    if denied:
        return denied
    form = AssignPilotForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        original = booking.assigned_pilot
        notify = data["notify_passenger"]
        if original is not None:
            removed = f"Removed assigned pilot {original.name} ({as_phone_number(original.phone_number)})"
            if data["new_pilot_message"]:
                removed += f" due to {data['new_pilot_message']}"
            add_event(booking, request.user, removed)

        if data["new_pilot"]:
            assigned = data["new_pilot"]
            set_pilot(booking, assigned)
        else:
            assigned = assign_new_pilot(booking)

        if assigned is not None:
            messaging.send_new_pilot_message(booking, notify)
            if original is not None and original != assigned:
                messaging.send_pilot_unassigned_message(booking, original)
            verb = "Forced booking to" if data["new_pilot"] else "Assigned booking to"
            add_event(booking, request.user, f"{verb} {assigned.name} ({as_phone_number(assigned.phone_number)})")
            if notify:
                add_event(booking, request.user, f"Sent status update to passenger, {booking.passenger_name} "
                                                 f"({as_phone_number(booking.passenger_phone)})")
        elif original is not None:
            coordinator = settings.BOOKING_COORDINATOR
            messaging.send_missing_pilot_message(booking)
            messaging.send_pilot_unassigned_message(booking, original)
            add_event(booking, request.user, "No pilots available, sent message to tandem coordinator "
                                             f"{coordinator['name']} ({as_phone_number(coordinator['phone_number'])})")
            add_event(booking, request.user, f"Sent status update to passenger, {booking.passenger_name} "
                                             f"({as_phone_number(booking.passenger_phone)})")
        else:
            messages.error(request, "No pilots available. Please select pilot manually")
            return redirect("booking_assign_pilot", booking.id)
        return redirect("booking_details", booking.id)

    return render(request, "booking/staff/booking_assign_pilot.html", {
        "form": form,
        "booking": booking,
        "available_pilots": find_available_pilots(booking.booking_date, booking.time_slot, include_unavailable=True),
    })


@validated_required
@require_POST
def booking_add_message(request, pk):
    booking = get_object_or_404(Booking.objects.select_related("assigned_pilot"), pk=pk)
    denied = _deny_unless_editable(request, booking, "add messages")
    if denied:
        return denied
    form = AddMessageForm(request.POST)
    if form.is_valid():
        text = form.cleaned_data["event_message"].strip()
        send = form.cleaned_data["send_to_passenger"]
        add_event(booking, request.user, text + (" (sent to passenger)" if send else ""))
        if send:
            messaging.send_booking_information_message(text, booking, request.user)
    return redirect("booking_details", booking.id)


@validated_required
def booking_complete(request, pk):
    booking = get_object_or_404(Booking.objects.select_related("assigned_pilot"), pk=pk)
    denied = _deny_unless_editable(request, booking, "confirm booking")
    if denied:
        return denied
    form = CompleteBookingForm(request.POST or None, initial={"passenger_fee": int(booking.passenger_fee)})
    if request.method == "POST" and form.is_valid():
        booking.passenger_fee = form.cleaned_data["passenger_fee"]
        booking.canceled = False
        booking.completed = True
        booking.save(update_fields=["passenger_fee", "canceled", "completed"])
        add_event(booking, request.user, "booking confirmed")
        return redirect("booking_details", booking.id)
    return render(request, "booking/staff/booking_complete.html", {"form": form, "booking": booking})


# --- Availability -----------------------------------------------------------------------------


@validated_required
def pilot_availability(request):
    today = timezone.localdate()
    pilot = request.user
    if request.GET.get("user") and request.user.is_admin:
        pilot = get_object_or_404(User, pk=request.GET["user"])
    grid = month_grid(_parse_date(request.GET.get("date"), today))
    available = set(PilotAvailability.objects.filter(pilot=pilot, date__range=(grid.start, grid.end))
                    .values_list("date", "time_slot"))
    booked = set(pilot.booked_flights.filter(canceled=False, booking__canceled=False,
                                             booking__booking_date__range=(grid.start, grid.end))
                 .values_list("booking__booking_date", "booking__time_slot"))
    weeks = []
    for week in grid.weeks:
        row = []
        for day in week:
            slots = []
            for slot, label in enumerate(TIME_SLOTS):
                is_booked = (day, slot) in booked
                is_available = (day, slot) in available
                state = "booked" if is_booked else ("available" if is_available else "unavailable")
                slots.append({"slot": slot, "label": label, "state": state, "available": is_available})
            row.append({"date": day, "in_past": day < today, "in_month": day.month == grid.month_start.month,
                        "slots": slots, "bookings": sum(1 for s in slots if s["state"] == "booked"),
                        "any_free": any(s["state"] == "available" for s in slots)})
        weeks.append(row)
    return render(request, "booking/staff/pilot_availability.html", {
        "pilot": pilot, "grid": grid, "weeks": weeks,
        "month_name": f"{MONTH_NAMES[grid.month_start.month - 1]} {grid.month_start.year}",
    })


@validated_required
@require_POST
def set_availability(request):
    try:
        changes = json.loads(request.body)
        if not isinstance(changes, list):
            raise ValueError
    except ValueError:
        return HttpResponseBadRequest("Expected a JSON list")

    today = timezone.localdate()
    newly_available = []
    with transaction.atomic():
        for change in changes:
            try:
                day = date_cls.fromisoformat(change["date"])
                slot = int(change["time_slot"])
                pilot_id = int(change.get("pilot_id") or request.user.id)
                available = bool(change["available"])
            except (KeyError, TypeError, ValueError):
                return HttpResponseBadRequest("Invalid availability")
            if not 0 <= slot < len(TIME_SLOTS) or day < today:
                continue
            if pilot_id != request.user.id and not request.user.is_admin:
                raise PermissionDenied
            if available:
                _, created = PilotAvailability.objects.get_or_create(pilot_id=pilot_id, date=day, time_slot=slot)
                if created:
                    newly_available.append((day, slot))
            else:
                PilotAvailability.objects.filter(pilot_id=pilot_id, date=day, time_slot=slot).delete()

    # A newly available pilot may make it possible to fly bookings that are still missing a pilot.
    for day, slot in newly_available:
        waiting = (Booking.objects.filter(assigned_pilot__isnull=True, canceled=False, booking_date=day,
                                          time_slot=slot).order_by("date_registered").first())
        if waiting is None:
            continue
        pilot = assign_new_pilot(waiting)
        if pilot is not None:
            add_event(waiting, None, f"Assigned to {pilot.name} ({as_phone_number(pilot.phone_number)}) "
                                     "after the pilot registered availability")
            messaging.send_new_pilot_message(waiting, notify_passenger=True)
    return JsonResponse({"result": "ok"})


@validated_required
def availability_overview(request):
    today = timezone.localdate()
    grid = month_grid(_parse_date(request.GET.get("date"), today))
    availabilities, bookings, unassigned = slot_overview(grid.start, grid.end)
    weeks = []
    for week in grid.weeks:
        row = []
        for day in week:
            slots, total_free, total_booked, total_unassigned = [], 0, 0, 0
            for slot, label in enumerate(TIME_SLOTS):
                booked = bookings.get((day, slot), [])
                busy = {bp.pilot_id for bp in booked}
                active = availabilities.get((day, slot), [])
                free = [p for p in active if p.id not in busy]
                waiting = unassigned.get((day, slot), [])
                slots.append({"label": label, "active": len(active), "free": free,
                              "booked": len(booked), "unassigned": len(waiting)})
                total_free += len(free)
                total_booked += len(booked)
                total_unassigned += len(waiting)
            best = max(slots, key=lambda s: len(s["free"]))
            row.append({"date": day, "in_past": day < today, "in_month": day.month == grid.month_start.month,
                        "slots": slots, "free": total_free, "booked": total_booked, "unassigned": total_unassigned,
                        "best": best if best["free"] else None})
        weeks.append(row)
    return render(request, "booking/staff/availability_overview.html", {
        "grid": grid, "weeks": weeks,
        "month_name": f"{MONTH_NAMES[grid.month_start.month - 1]} {grid.month_start.year}",
    })


# --- Reports ----------------------------------------------------------------------------------


def _year_range(year):
    today = timezone.localdate()
    from_date = date_cls(year, 1, 1)
    to_date = min(date_cls(year + 1, 1, 1), today)
    return from_date, to_date


@validated_required
def report_completed(request):
    try:
        year = int(request.GET.get("year", timezone.localdate().year))
    except ValueError:
        year = timezone.localdate().year
    from_date, to_date = _year_range(year)
    pilot = None
    if not request.user.is_admin:
        pilot = request.user
    elif request.GET.get("pilot"):
        pilot = get_object_or_404(User, pk=request.GET["pilot"])
    bookings = Booking.objects.filter(canceled=False, booking_date__gte=from_date, booking_date__lt=to_date)
    if pilot:
        bookings = bookings.filter(assigned_pilot=pilot)
    return render(request, "booking/staff/report_completed.html", {
        "bookings": bookings.select_related("assigned_pilot").order_by("booking_date", "time_slot"),
        "year": year, "pilot": pilot,
    })


@admin_required
def report_by_pilot(request):
    try:
        year = int(request.GET.get("year", timezone.localdate().year))
    except ValueError:
        year = timezone.localdate().year
    from_date, to_date = _year_range(year)
    stats = (
        User.objects.filter(
            assigned_bookings__canceled=False,
            assigned_bookings__passenger_fee__gt=0,
            assigned_bookings__booking_date__gte=from_date,
            assigned_bookings__booking_date__lt=to_date,
        )
        .annotate(
            completed=Count("assigned_bookings", filter=Q(assigned_bookings__completed=True)),
            missing=Count("assigned_bookings", filter=Q(assigned_bookings__completed=False)),
        )
    )
    rows = sorted(stats, key=lambda u: -(u.completed + u.missing))
    totals = Counter()
    for row in rows:
        totals["completed"] += row.completed
        totals["missing"] += row.missing
    totals["total"] = totals["completed"] + totals["missing"]
    return render(request, "booking/staff/report_by_pilot.html", {"rows": rows, "year": year, "totals": totals})


@validated_required
def report_mine(request):
    today = timezone.localdate()
    from_date = _parse_date(request.GET.get("from"), today - timedelta(days=30))
    to_date = _parse_date(request.GET.get("to"), today)
    bookings = list(
        Booking.objects.filter(canceled=False, assigned_pilot=request.user,
                               booking_date__gte=from_date, booking_date__lte=to_date)
        .select_related("assigned_pilot").order_by("booking_date", "time_slot")
    )
    completed = [b for b in bookings if b.completed]
    report = "\n".join(
        f"Dato: {b.booking_date:%d.%m.%Y}\nPilot: {request.user.name}\nPassasjer: {b.passenger_name}\n"
        "Betalingsmetode: \n"
        for b in completed
    )
    return render(request, "booking/staff/report_mine.html", {
        "bookings": bookings, "from_date": from_date, "to_date": to_date,
        "report": report, "completed_count": len(completed),
    })


# --- Users ------------------------------------------------------------------------------------


@validated_required
def user_list(request):
    return render(request, "booking/staff/user_list.html", {"users": User.objects.order_by("name", "email")})


@admin_required
def user_edit(request, pk):
    user = get_object_or_404(User, pk=pk)
    form = UserEditForm(request.POST or None, instance=user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "User saved")
        return redirect(reverse("user_edit", args=[user.pk]))
    return render(request, "booking/staff/user_edit.html", {"form": form, "edited_user": user})


@admin_required
def user_delete(request):
    """Confirm (GET) and delete (POST) the users given as ``ids``; admins cannot delete themselves."""
    ids = [pk for pk in (request.POST if request.method == "POST" else request.GET).getlist("ids") if pk.isdigit()]
    users = list(User.objects.filter(pk__in=ids).exclude(pk=request.user.pk).order_by("name", "email"))
    if str(request.user.pk) in ids:
        messages.error(request, "You cannot delete your own user")
    if not users:
        if str(request.user.pk) not in ids:
            messages.error(request, "Select at least one user to delete")
        return redirect("user_list")
    if request.method == "POST":
        names = ", ".join(str(u) for u in users)
        User.objects.filter(pk__in=[u.pk for u in users]).delete()
        logger.info("Users %s deleted by %s", ", ".join(u.email for u in users), request.user.email)
        messages.success(request, f"Deleted {names}")
        return redirect("user_list")
    bookings = Booking.objects.filter(assigned_pilot__in=users)
    return render(request, "booking/staff/user_delete.html", {
        "users": users,
        "assigned_bookings": bookings.filter(canceled=False).count(),
        "completed_bookings": bookings.filter(completed=True).count(),
        "availabilities": PilotAvailability.objects.filter(pilot__in=users).count(),
    })


@admin_required
def data_import(request):
    """Upload an SQLite database of this application and import its data (see ``services.data_import``)."""
    context = {"counts": None}
    form = DataImportForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        upload, dry_run = form.cleaned_data["database"], form.cleaned_data["dry_run"]
        warnings = []
        fd, path = tempfile.mkstemp(suffix=".sqlite3")
        try:
            with os.fdopen(fd, "wb") as f:
                for chunk in upload.chunks():
                    f.write(chunk)
            counts = DataImporter(warn=warnings.append).run(read_sqlite(path), dry_run)
        except DataImportError as exc:
            form.add_error("database", str(exc))
        except DatabaseError as exc:
            logger.exception("Data import from %s failed", upload.name)
            form.add_error("database", f"The import failed and nothing was saved: {exc}")
        else:
            if not dry_run:
                logger.info("Data imported from %s by %s: %s", upload.name, request.user.email, counts)
                form = DataImportForm()
            context.update(counts=counts, dry_run=dry_run, warnings=warnings, file_name=upload.name)
        finally:
            os.unlink(path)
    context["form"] = form
    return render(request, "booking/staff/data_import.html", context)
