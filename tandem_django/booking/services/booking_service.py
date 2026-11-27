"""Pilot availability, fair pilot assignment and calendar helpers."""

import calendar
import random
from collections import Counter
from dataclasses import dataclass, field
from datetime import date as date_cls, timedelta

from ..models import TIME_SLOTS, BookedPilot, Booking, BookingEvent, PilotAvailability, User
from .passenger_assignment import max_pilot_matching

# A flight on the same day weighs much more than flights in the surrounding period,
# to avoid one pilot getting many flights on a single day.
SAME_DAY_PRIORITY_WEIGHT = 1000
PRIORITY_WINDOW_BEFORE = timedelta(days=30)
PRIORITY_WINDOW_AFTER = timedelta(days=14)


@dataclass
class AvailablePilot:
    pilot: User
    priority: int
    available: bool
    booked: bool


def _active_booked_pilots():
    return BookedPilot.objects.filter(canceled=False, booking__canceled=False)


def find_available_pilots(booking_date, time_slot, include_unavailable=False):
    """Return pilots with their priority (lower is better) for the given date/time slot."""
    pilots = list(User.objects.filter(is_pilot=True, is_active=True))
    available_ids = set(
        PilotAvailability.objects.filter(date=booking_date, time_slot=time_slot).values_list("pilot_id", flat=True)
    )
    active = _active_booked_pilots()
    paid = active.filter(booking__passenger_fee__gt=0)
    window_counts = Counter(
        paid.filter(
            booking__booking_date__range=(
                booking_date - PRIORITY_WINDOW_BEFORE,
                booking_date + PRIORITY_WINDOW_AFTER,
            )
        )
        .exclude(booking__booking_date=booking_date, booking__time_slot=time_slot)
        .values_list("pilot_id", flat=True)
    )
    same_day_counts = Counter(paid.filter(booking__booking_date=booking_date).values_list("pilot_id", flat=True))
    busy_ids = set(
        active.filter(booking__booking_date=booking_date, booking__time_slot=time_slot).values_list(
            "pilot_id", flat=True
        )
    )

    result = []
    for pilot in pilots:
        booked = pilot.id in busy_ids
        available = pilot.id in available_ids and not booked
        if available or include_unavailable:
            result.append(
                AvailablePilot(
                    pilot=pilot,
                    priority=window_counts[pilot.id] + SAME_DAY_PRIORITY_WEIGHT * same_day_counts[pilot.id],
                    available=available,
                    booked=booked,
                )
            )
    result.sort(key=lambda ap: (not ap.available, ap.priority, ap.pilot.name))
    return result


def set_pilot(booking, pilot):
    """Make ``pilot`` (or nobody) the assigned pilot, canceling earlier assignments."""
    booking.booked_pilots.filter(canceled=False).update(canceled=True)
    booking.assigned_pilot = pilot
    booking.save(update_fields=["assigned_pilot"])
    if pilot is not None:
        BookedPilot.objects.create(booking=booking, pilot=pilot)


def assign_new_pilots(bookings):
    """Fairly assign a pilot to each (saved) booking. All bookings must be on the same date.

    Pilots previously assigned to any of the bookings are not reused. Returns the list of
    assigned pilots (bookings without an available pilot get no pilot).
    """
    if not bookings:
        raise ValueError("No bookings to assign pilots to")
    booking_date = bookings[0].booking_date
    if any(b.booking_date != booking_date for b in bookings):
        raise ValueError("All bookings must be on the same date")

    used_pilot_ids = set(
        BookedPilot.objects.filter(booking__in=bookings).values_list("pilot_id", flat=True)
    )
    assigned = []
    for booking in bookings:
        candidates = [
            ap
            for ap in find_available_pilots(booking_date, booking.time_slot)
            if ap.pilot.id not in used_pilot_ids and ap.pilot.in_weight_range(booking.passenger_weight)
        ]
        selected = None
        if candidates:
            best = min(ap.priority for ap in candidates)
            selected = random.choice([ap.pilot for ap in candidates if ap.priority == best])
        set_pilot(booking, selected)
        if selected is not None:
            used_pilot_ids.add(selected.id)
            assigned.append(selected)
    return assigned


def assign_new_pilot(booking):
    assigned = assign_new_pilots([booking])
    return assigned[0] if assigned else None


def add_event(booking, user, message):
    if user is not None and not getattr(user, "is_authenticated", False):
        user = None
    return BookingEvent.objects.create(booking=booking, user=user, event_message=message)


# --- Calendar helpers -------------------------------------------------------------------------


@dataclass
class MonthGrid:
    month_start: date_cls
    start: date_cls
    end: date_cls
    prev_month: date_cls
    next_month: date_cls
    days: list = field(default_factory=list)

    @property
    def weeks(self):
        return [self.days[i : i + 7] for i in range(0, len(self.days), 7)]


def month_grid(any_day):
    """Calendar grid for the month of ``any_day``, padded to whole weeks (Monday first)."""
    month_start = any_day.replace(day=1)
    last_day = month_start.replace(day=calendar.monthrange(month_start.year, month_start.month)[1])
    start = month_start - timedelta(days=month_start.weekday())
    end = last_day + timedelta(days=6 - last_day.weekday())
    prev_month = (month_start - timedelta(days=1)).replace(day=1)
    next_month = last_day + timedelta(days=1)
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    return MonthGrid(month_start, start, end, prev_month, next_month, days)


def slot_overview(start, end):
    """Availabilities, active pilot bookings and unassigned bookings per (date, time slot)."""
    availabilities = {}
    for a in PilotAvailability.objects.filter(date__range=(start, end)).select_related("pilot"):
        availabilities.setdefault((a.date, a.time_slot), []).append(a.pilot)
    bookings = {}
    for bp in _active_booked_pilots().filter(booking__booking_date__range=(start, end)).select_related(
        "booking", "pilot"
    ):
        bookings.setdefault((bp.booking.booking_date, bp.booking.time_slot), []).append(bp)
    unassigned = {}
    for b in Booking.objects.filter(assigned_pilot__isnull=True, canceled=False, booking_date__range=(start, end)):
        unassigned.setdefault((b.booking_date, b.time_slot), []).append(b)
    return availabilities, bookings, unassigned


def booking_calendar(any_day, passenger_weights, today):
    """Public booking calendar: per day/time slot, how many of the passengers can be flown."""
    grid = month_grid(any_day)
    availabilities, bookings, _ = slot_overview(grid.start, grid.end)
    days = []
    for day in grid.days:
        slots = []
        for slot, label in enumerate(TIME_SLOTS):
            busy = {bp.pilot_id for bp in bookings.get((day, slot), [])}
            free = [p for p in availabilities.get((day, slot), []) if p.id not in busy]
            possible = max_pilot_matching(free, passenger_weights) if day >= today else 0
            slots.append({"slot": slot, "label": label, "possible": possible,
                          "ok": possible >= len(passenger_weights) and day >= today})
        days.append({
            "date": day,
            "in_month": day.month == grid.month_start.month,
            "in_past": day < today,
            "slots": slots,
            "available": any(s["ok"] for s in slots),
        })
    return grid, days
