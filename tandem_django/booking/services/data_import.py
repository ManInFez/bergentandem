"""Import bookings, users and history from another database into this site's database.

The importer works on rows in the format of the old ASP.NET application (see ``LEGACY_TABLES``). They come
either from a restored SQL Server backup (``import_mssql_backup``) or from an SQLite database of this Django
application (``read_sqlite``), which is converted to the same format.

Records keep their original IDs and timestamps, so importing again updates them instead of creating
duplicates. Users are matched by e-mail; existing users keep their password and settings.
"""

import sqlite3
import uuid
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from ..models import BookedPilot, Booking, BookingEvent, PilotAvailability, SentSmsMessage, SentSmsMessagePart, User

BATCH_SIZE = 500

# Legacy table names; versions before the RTM rename (2016) used singular names.
LEGACY_TABLES = {
    "users": ["AspNetUsers"],
    "bookings": ["Bookings", "Booking"],
    "booked_pilots": ["BookedPilots", "BookedPilot"],
    "events": ["BookingEvent", "BookingEvents"],
    "availabilities": ["PilotAvailabilities", "PilotAvailability"],
    "sms_messages": ["SentSmsMessages", "SentSmsMessage"],
    "sms_parts": ["SentSmsMessageParts", "SentSmsMessagePart"],
}
REQUIRED_TABLES = ("users", "bookings")

# Django SQLite table -> (model, {Django column: legacy column}) for each legacy table.
SQLITE_TABLES = {
    "users": (User, {
        "id": "Id", "email": "Email", "name": "Name", "phone_number": "PhoneNumber", "is_pilot": "IsPilot",
        "is_admin": "IsAdmin", "email_notification": "EmailNotification", "sms_notification": "SmsNotification",
        "min_passenger_weight": "MinPassengerWeight", "max_passenger_weight": "MaxPassengerWeight",
        # Only present in Django databases: a Django password hash and the active flag.
        "password": "DjangoPassword", "is_active": "IsActive",
    }),
    "bookings": (Booking, {
        "id": "Id", "date_registered": "DateRegistered", "booking_date": "BookingDate", "time_slot": "TimeSlot",
        "canceled": "Canceled", "completed": "Completed", "passenger_fee": "PassengerFee",
        "passenger_weight": "PassengerWeight", "passenger_name": "PassengerName",
        "passenger_email": "PassengerEmail", "passenger_phone": "PassengerPhone", "comment": "Comment",
        "assigned_pilot_id": "AssignedPilotId", "primary_booking_id": "PrimaryBookingId",
    }),
    "booked_pilots": (BookedPilot, {
        "id": "Id", "booking_id": "BookingId", "pilot_id": "PilotId", "assigned_date": "AssignedDate",
        "confirmed": "Confirmed", "canceled": "Canceled",
    }),
    "events": (BookingEvent, {
        "id": "Id", "booking_id": "BookingId", "event_date": "EventDate", "event_message": "EventMessage",
        "user_id": "UserId",
    }),
    "availabilities": (PilotAvailability, {"id": "Id", "pilot_id": "PilotId", "date": "Date", "time_slot": "TimeSlot"}),
    "sms_messages": (SentSmsMessage, {
        "id": "Id", "booking_id": "BookingId", "recipient_number": "RecipientNumber",
        "message_text": "MessageText", "sent_date": "SentDate",
    }),
    "sms_parts": (SentSmsMessagePart, {
        "id": "Id", "message_id": "MessageId", "gateway_message_id": "GatewayMessageId",
        "status_code": "StatusCode", "status_text": "StatusText", "delivery_report_date": "DeliveryReportDate",
        "delivery_report_status": "DeliveryReportStatus", "delivery_report_error_code": "DeliveryReportErrorCode",
    }),
}


class DataImportError(Exception):
    pass


class DryRunRollback(Exception):
    pass


def read_sqlite(path):
    """Read an SQLite database of this application into legacy-format rows for ``DataImporter``."""
    with open(path, "rb") as f:
        if f.read(16) != b"SQLite format 3\x00":
            raise DataImportError("The file is not an SQLite database")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        existing = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        tables = {}
        for key, (model, columns) in SQLITE_TABLES.items():
            table = model._meta.db_table
            if table not in existing:
                if key in REQUIRED_TABLES:
                    raise DataImportError(f"Not a Tandem Booking database: table {table} is missing")
                tables[key] = []
                continue
            available = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
            selected = [column for column in columns if column in available]
            fields = {f.column: f for f in model._meta.concrete_fields}
            quoted = ", ".join(f'"{column}"' for column in selected)
            cursor = conn.execute(f'SELECT {quoted} FROM "{table}"')
            tables[key] = [
                {columns[c]: sqlite_value(fields[c], value) for c, value in zip(selected, row)} for row in cursor
            ]
        return tables
    except (sqlite3.DatabaseError, ValidationError, ValueError) as exc:
        raise DataImportError(f"Could not read the SQLite database: {exc}")
    finally:
        conn.close()


def sqlite_value(field, value):
    if value is None:
        return None
    if field.is_relation:
        field = field.target_field
    if field.get_internal_type() == "DateTimeField" and isinstance(value, str):
        # Django stores UTC timestamps without time zone information in SQLite.
        return datetime.fromisoformat(value)
    return field.to_python(value)


class DataImporter:
    """Imports legacy-format rows; ``counts`` holds created/updated/skipped per record type."""

    def __init__(self, warn=None):
        self.warn = warn or (lambda message: None)
        self.counts = {}

    def run(self, tables, dry_run=False):
        """Import everything in one transaction; a dry run rolls it back. Returns ``counts``."""
        self.counts = {}
        try:
            with transaction.atomic():
                self.import_all(tables)
                if dry_run:
                    raise DryRunRollback
        except DryRunRollback:
            pass
        return self.counts

    def count(self, label, key, n=1):
        self.counts.setdefault(label, {"created": 0, "updated": 0, "unchanged": 0, "skipped": 0})[key] += n

    def import_all(self, tables):
        users = self.import_users(tables["users"])
        bookings = self.import_bookings(tables["bookings"], users)
        self.import_booked_pilots(tables["booked_pilots"], users, bookings)
        self.import_events(tables["events"], users, bookings)
        self.import_availabilities(tables["availabilities"], users)
        messages = self.import_sms_messages(tables["sms_messages"], bookings)
        self.import_sms_parts(tables["sms_parts"], messages)

    def import_users(self, rows):
        """Returns source user id -> Django user id.

        New users get the password from a Django database, otherwise no usable password. Existing users
        keep their password and settings, only empty profile fields are filled in, and roles are only
        added, never removed.
        """
        mapping = {}
        for row in rows:
            email = text(row.get("Email")) or text(row.get("UserName"))
            if "@" not in email:
                self.warn(f"Skipping user {row.get('Id')} without an e-mail address")
                self.count("Users", "skipped")
                continue
            email = User.objects.normalize_email(email)
            profile = {
                "name": text(row.get("Name"), User, "name"),
                "phone_number": text(row.get("PhoneNumber"), User, "phone_number"),
                "min_passenger_weight": positive(row.get("MinPassengerWeight")),
                "max_passenger_weight": positive(row.get("MaxPassengerWeight")),
            }
            user = User.objects.filter(email__iexact=email).first()
            if user is None:
                user = User(
                    email=email,
                    is_pilot=bool(row.get("IsPilot")),
                    is_admin=bool(row.get("IsAdmin")),
                    is_active=row.get("IsActive") is not False,
                    email_notification=row.get("EmailNotification") is not False,
                    sms_notification=row.get("SmsNotification") is not False,
                    **profile,
                )
                if row.get("DjangoPassword"):
                    user.password = text(row["DjangoPassword"], User, "password")
                else:
                    user.set_unusable_password()
                user.save()
                self.count("Users", "created")
            else:
                before = [getattr(user, f) for f in ("is_pilot", "is_admin", *profile)]
                user.is_pilot = user.is_pilot or bool(row.get("IsPilot"))
                user.is_admin = user.is_admin or bool(row.get("IsAdmin"))
                for field, value in profile.items():
                    if getattr(user, field) in (None, "") and value not in (None, ""):
                        setattr(user, field, value)
                if before != [getattr(user, f) for f in ("is_pilot", "is_admin", *profile)]:
                    user.save()
                    self.count("Users", "updated")
                else:
                    self.count("Users", "unchanged")
            mapping[user_key(row.get("Id"))] = user.pk
        return mapping

    def upsert(self, model, label, objects, timestamp_field=None):
        """Insert or update ``objects`` by primary key, keeping their original timestamps."""
        if not objects:
            return
        ids = [obj.pk for obj in objects]
        existing = {}
        for start in range(0, len(ids), BATCH_SIZE):
            existing.update(model.objects.in_bulk(ids[start : start + BATCH_SIZE]))
        fields = [f for f in model._meta.concrete_fields if not f.primary_key]
        new = [obj for obj in objects if obj.pk not in existing]
        changed = [
            obj for obj in objects
            if obj.pk in existing and any(getattr(obj, f.attname) != getattr(existing[obj.pk], f.attname) for f in fields)
        ]
        if timestamp_field:
            timestamps = {obj.pk: getattr(obj, timestamp_field) or timezone.now() for obj in new}
        model.objects.bulk_create(new, batch_size=BATCH_SIZE)
        if timestamp_field:
            # bulk_create applies auto_now_add; restore the original values afterwards.
            for obj in new:
                setattr(obj, timestamp_field, timestamps[obj.pk])
            model.objects.bulk_update(new, [timestamp_field], batch_size=BATCH_SIZE)
        model.objects.bulk_update(changed, [f.name for f in fields], batch_size=BATCH_SIZE)
        self.count(label, "created", len(new))
        self.count(label, "updated", len(changed))
        self.count(label, "unchanged", len(existing) - len(changed))

    def import_bookings(self, rows, users):
        ids = {to_uuid(row["Id"]) for row in rows}
        referenced = {to_uuid(row.get("PrimaryBookingId")) for row in rows} - ids - {None}
        known = ids | existing_ids(Booking, referenced)
        objects = []
        for row in rows:
            primary = to_uuid(row.get("PrimaryBookingId"))
            objects.append(
                Booking(
                    id=to_uuid(row["Id"]),
                    date_registered=aware(row.get("DateRegistered")),
                    booking_date=to_date(row["BookingDate"]),
                    time_slot=time_slot(row.get("TimeSlot")),
                    canceled=bool(row.get("Canceled")),
                    completed=bool(row.get("Completed")),
                    passenger_fee=Decimal(row.get("PassengerFee") or 0),
                    passenger_weight=positive(row.get("PassengerWeight")),
                    passenger_name=text(row.get("PassengerName"), Booking, "passenger_name"),
                    passenger_email=text(row.get("PassengerEmail"), Booking, "passenger_email"),
                    passenger_phone=text(row.get("PassengerPhone"), Booking, "passenger_phone"),
                    comment=text(row.get("Comment")),
                    assigned_pilot_id=users.get(user_key(row.get("AssignedPilotId"))),
                    primary_booking_id=primary if primary in known else None,
                )
            )
        self.upsert(Booking, "Bookings", objects, "date_registered")
        return known

    def import_booked_pilots(self, rows, users, bookings):
        objects = []
        for row in rows:
            booking_id = to_uuid(row.get("BookingId"))
            pilot_id = users.get(user_key(row.get("PilotId")))
            if booking_id not in bookings or pilot_id is None:
                self.count("Pilot assignments", "skipped")
                continue
            objects.append(
                BookedPilot(
                    id=to_uuid(row["Id"]),
                    booking_id=booking_id,
                    pilot_id=pilot_id,
                    assigned_date=aware(row.get("AssignedDate")),
                    confirmed=bool(row.get("Confirmed")),
                    canceled=bool(row.get("Canceled")),
                )
            )
        self.upsert(BookedPilot, "Pilot assignments", objects, "assigned_date")

    def import_events(self, rows, users, bookings):
        objects = []
        for row in rows:
            booking_id = to_uuid(row.get("BookingId"))
            if booking_id not in bookings:
                self.count("Booking events", "skipped")
                continue
            objects.append(
                BookingEvent(
                    id=to_uuid(row["Id"]),
                    booking_id=booking_id,
                    event_date=aware(row.get("EventDate")),
                    event_message=text(row.get("EventMessage")),
                    user_id=users.get(user_key(row.get("UserId"))),
                )
            )
        self.upsert(BookingEvent, "Booking events", objects, "event_date")

    def import_availabilities(self, rows, users):
        # (pilot, date, time slot) must be unique; existing rows with another id win.
        taken = {
            (pilot_id, day, slot): pk
            for pk, pilot_id, day, slot in PilotAvailability.objects.filter(pilot_id__in=set(users.values()))
            .values_list("pk", "pilot_id", "date", "time_slot")
        }
        objects = []
        for row in rows:
            pilot_id = users.get(user_key(row.get("PilotId")))
            if pilot_id is None or row.get("Date") is None:
                self.count("Pilot availability", "skipped")
                continue
            obj = PilotAvailability(
                id=to_uuid(row["Id"]), pilot_id=pilot_id, date=to_date(row["Date"]), time_slot=time_slot(row.get("TimeSlot"))
            )
            if taken.setdefault((obj.pilot_id, obj.date, obj.time_slot), obj.pk) != obj.pk:
                self.count("Pilot availability", "skipped")
                continue
            objects.append(obj)
        self.upsert(PilotAvailability, "Pilot availability", objects)

    def import_sms_messages(self, rows, bookings):
        objects = []
        for row in rows:
            booking_id = to_uuid(row.get("BookingId"))
            objects.append(
                SentSmsMessage(
                    id=to_uuid(row["Id"]),
                    booking_id=booking_id if booking_id in bookings else None,
                    recipient_number=text(row.get("RecipientNumber"), SentSmsMessage, "recipient_number"),
                    message_text=text(row.get("MessageText")),
                    sent_date=aware(row.get("SentDate")),
                )
            )
        self.upsert(SentSmsMessage, "SMS messages", objects, "sent_date")
        return {obj.pk for obj in objects}

    def import_sms_parts(self, rows, messages):
        objects = []
        for row in rows:
            message_id = to_uuid(row.get("MessageId"))
            if message_id not in messages:
                self.count("SMS message parts", "skipped")
                continue
            objects.append(
                SentSmsMessagePart(
                    id=to_uuid(row["Id"]),
                    message_id=message_id,
                    gateway_message_id=text(row.get("GatewayMessageId"), SentSmsMessagePart, "gateway_message_id"),
                    status_code=text(row.get("StatusCode"), SentSmsMessagePart, "status_code"),
                    status_text=text(row.get("StatusText")),
                    delivery_report_date=aware(row.get("DeliveryReportDate")),
                    delivery_report_status=text(row.get("DeliveryReportStatus"), SentSmsMessagePart, "delivery_report_status"),
                    delivery_report_error_code=text(
                        row.get("DeliveryReportErrorCode"), SentSmsMessagePart, "delivery_report_error_code"
                    ),
                )
            )
        self.upsert(SentSmsMessagePart, "SMS message parts", objects)


def existing_ids(model, ids):
    ids = list(ids)
    found = set()
    for start in range(0, len(ids), BATCH_SIZE):
        found.update(model.objects.filter(pk__in=ids[start : start + BATCH_SIZE]).values_list("pk", flat=True))
    return found


def text(value, model=None, field_name=None):
    value = "" if value is None else str(value).strip()
    if model is not None and model._meta.get_field(field_name).max_length:
        value = value[: model._meta.get_field(field_name).max_length]
    return value


def to_uuid(value):
    if value in (None, ""):
        return None
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def user_key(value):
    return str(value).strip().lower() if value else None


def aware(value):
    """Source timestamps are in UTC without time zone information."""
    if value is None:
        return None
    if not isinstance(value, datetime):
        value = datetime.combine(value, datetime.min.time())
    return value if timezone.is_aware(value) else timezone.make_aware(value, dt_timezone.utc)


def to_date(value):
    return value.date() if isinstance(value, datetime) else value


def positive(value):
    return int(value) if value is not None and int(value) >= 0 else None


def time_slot(value):
    return max(0, int(value or 0))
