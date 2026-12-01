"""Import a SQL Server backup (.bak) from the old ASP.NET application into the Django database.

Only SQL Server can read .bak files, so the backup is restored into a temporary SQL Server Docker
container and its tables are copied into the configured database (SQLite by default). Records keep
their original IDs and timestamps, so running the import again updates them instead of creating
duplicates. Users are matched by e-mail; new users get no usable password and must use "Forgot password".

Requires Docker and ``pip install -r requirements-import.txt``.
"""

import secrets
import subprocess
import time
import uuid
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from booking.models import BookedPilot, Booking, BookingEvent, PilotAvailability, SentSmsMessage, SentSmsMessagePart, User

DEFAULT_IMAGE = "mcr.microsoft.com/mssql/server:2022-latest"
BACKUP_PATH_IN_CONTAINER = "/var/opt/mssql/import.bak"
RESTORED_DB = "legacy_import"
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


class DryRunRollback(Exception):
    pass


class Command(BaseCommand):
    help = "Import a SQL Server backup (.bak) of the old ASP.NET application into this site's database."

    def add_arguments(self, parser):
        parser.add_argument("backup", type=Path, help="Path to the .bak file")
        parser.add_argument("--dry-run", action="store_true", help="Show what would be imported without saving")
        parser.add_argument("--image", default=DEFAULT_IMAGE, help=f"SQL Server Docker image (default {DEFAULT_IMAGE})")
        parser.add_argument("--keep-container", action="store_true", help="Do not remove the SQL Server container")

    def handle(self, *args, backup, dry_run, image, keep_container, **options):
        try:
            import pymssql  # noqa: F401
        except ImportError:
            raise CommandError("pymssql is missing; run: pip install -r requirements-import.txt")
        if not backup.is_file():
            raise CommandError(f"File not found: {backup}")

        self.stdout.write(f"Target database: {settings.DATABASES['default']['NAME']}")
        tables = self.read_backup(backup.resolve(), image, keep_container)
        self.counts = {}
        try:
            with transaction.atomic():
                self.import_all(tables)
                if dry_run:
                    raise DryRunRollback
        except DryRunRollback:
            self.stdout.write(self.style.WARNING("Dry run: nothing was saved."))
        for label, count in self.counts.items():
            self.stdout.write(f"{label}: {count['created']} created, {count['updated']} updated, {count['skipped']} skipped")
        if not dry_run:
            self.stdout.write(self.style.SUCCESS("Import finished."))

    # --- SQL Server in Docker ---------------------------------------------------------------------

    def docker(self, *args, check=True):
        try:
            result = subprocess.run(["docker", *args], capture_output=True, text=True)
        except FileNotFoundError:
            raise CommandError("Docker is required but was not found")
        if check and result.returncode != 0:
            raise CommandError(f"docker {args[0]} failed: {result.stderr.strip()}")
        return result.stdout.strip()

    def read_backup(self, backup, image, keep_container):
        name = f"tandem-mssql-import-{uuid.uuid4().hex[:8]}"
        password = secrets.token_urlsafe(16) + "Aa1!"
        self.stdout.write(f"Starting SQL Server container {name} (first run downloads the image)...")
        # Runs as root so SQL Server can read the copied backup file.
        self.docker(
            "run", "-d", "--name", name, "--user", "root", "-e", "ACCEPT_EULA=Y", "-e", "MSSQL_PID=Developer",
            "-e", f"MSSQL_SA_PASSWORD={password}", "-p", "127.0.0.1::1433", image,
        )
        try:
            port = self.docker("port", name, "1433/tcp").splitlines()[0].rsplit(":", 1)[1]
            self.docker("cp", str(backup), f"{name}:{BACKUP_PATH_IN_CONTAINER}")
            conn = self.wait_for_server(name, port, password)
            try:
                cursor = conn.cursor()
                self.stdout.write("Restoring backup...")
                self.restore(cursor)
                self.stdout.write("Reading tables...")
                return self.read_tables(cursor)
            finally:
                conn.close()
        finally:
            if keep_container:
                self.stdout.write(f"Container {name} kept (127.0.0.1:{port}, user sa, password {password}).")
            else:
                self.docker("rm", "-f", "-v", name, check=False)

    def wait_for_server(self, name, port, password, timeout=180):
        import pymssql

        deadline = time.monotonic() + timeout
        while True:
            try:
                return pymssql.connect(
                    server="127.0.0.1", port=port, user="sa", password=password, autocommit=True, as_dict=True,
                    login_timeout=5,
                )
            except pymssql.Error:
                if self.docker("inspect", "-f", "{{.State.Running}}", name) != "true":
                    logs = self.docker("logs", "--tail", "20", name, check=False)
                    raise CommandError(f"SQL Server container stopped:\n{logs}")
                if time.monotonic() > deadline:
                    raise CommandError("SQL Server did not start in time")
                time.sleep(2)

    def restore(self, cursor):
        import pymssql

        try:
            cursor.execute("RESTORE HEADERONLY FROM DISK = %s", (BACKUP_PATH_IN_CONTAINER,))
            positions = [row["Position"] for row in cursor.fetchall() if row["BackupType"] == 1]
            if not positions:
                raise CommandError("The file does not contain a full database backup")
            position = max(positions)
            cursor.execute(
                "RESTORE FILELISTONLY FROM DISK = %s WITH FILE = %d", (BACKUP_PATH_IN_CONTAINER, position)
            )
            moves, params = [], [BACKUP_PATH_IN_CONTAINER, position]
            for index, row in enumerate(cursor.fetchall()):
                moves.append("MOVE %s TO %s")
                params += [row["LogicalName"], f"/var/opt/mssql/data/{RESTORED_DB}_{index}"]
            cursor.execute(
                f"RESTORE DATABASE [{RESTORED_DB}] FROM DISK = %s WITH FILE = %d, {', '.join(moves)}, RECOVERY",
                tuple(params),
            )
            while cursor.nextset():
                pass
        except pymssql.Error as exc:
            raise CommandError(f"Could not restore the backup: {sql_error(exc)}")

    def read_tables(self, cursor):
        cursor.execute(f"SELECT TABLE_NAME FROM [{RESTORED_DB}].INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA = 'dbo'")
        existing = {row["TABLE_NAME"].lower(): row["TABLE_NAME"] for row in cursor.fetchall()}
        tables = {}
        for key, candidates in LEGACY_TABLES.items():
            name = next((existing[c.lower()] for c in candidates if c.lower() in existing), None)
            if name is None:
                if key in REQUIRED_TABLES:
                    raise CommandError(f"Not a Tandem Booking database: table {candidates[0]} is missing")
                tables[key] = []
                continue
            cursor.execute(f"SELECT * FROM [{RESTORED_DB}].[dbo].[{name}]")
            tables[key] = cursor.fetchall()
        return tables

    # --- Import into Django -----------------------------------------------------------------------

    def count(self, label, key, n=1):
        self.counts.setdefault(label, {"created": 0, "updated": 0, "skipped": 0})[key] += n

    def import_all(self, tables):
        users = self.import_users(tables["users"])
        bookings = self.import_bookings(tables["bookings"], users)
        self.import_booked_pilots(tables["booked_pilots"], users, bookings)
        self.import_events(tables["events"], users, bookings)
        self.import_availabilities(tables["availabilities"], users)
        messages = self.import_sms_messages(tables["sms_messages"], bookings)
        self.import_sms_parts(tables["sms_parts"], messages)

    def import_users(self, rows):
        """Returns legacy user id -> Django user id.

        New users get no usable password. Existing users keep their password and settings, only empty
        profile fields are filled in, and roles are only added, never removed.
        """
        mapping = {}
        for row in rows:
            email = text(row.get("Email")) or text(row.get("UserName"))
            if "@" not in email:
                self.stdout.write(self.style.WARNING(f"Skipping user {row.get('Id')} without an e-mail address"))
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
                    email_notification=row.get("EmailNotification") is not False,
                    sms_notification=row.get("SmsNotification") is not False,
                    **profile,
                )
                user.set_unusable_password()
                user.save()
                self.count("Users", "created")
            else:
                user.is_pilot = user.is_pilot or bool(row.get("IsPilot"))
                user.is_admin = user.is_admin or bool(row.get("IsAdmin"))
                for field, value in profile.items():
                    if getattr(user, field) in (None, "") and value not in (None, ""):
                        setattr(user, field, value)
                user.save()
                self.count("Users", "updated")
            mapping[user_key(row.get("Id"))] = user.pk
        return mapping

    def upsert(self, model, label, objects, timestamp_field=None):
        """Insert or update ``objects`` by primary key, keeping their original timestamps."""
        if not objects:
            return
        existing = existing_ids(model, [obj.pk for obj in objects])
        new = [obj for obj in objects if obj.pk not in existing]
        old = [obj for obj in objects if obj.pk in existing]
        fields = [f.name for f in model._meta.concrete_fields if not f.primary_key]
        if timestamp_field:
            timestamps = {obj.pk: getattr(obj, timestamp_field) or timezone.now() for obj in objects}
        model.objects.bulk_create(new, batch_size=BATCH_SIZE)
        to_update = old
        if timestamp_field:
            # bulk_create applies auto_now_add; restore the original values afterwards.
            for obj in new:
                setattr(obj, timestamp_field, timestamps[obj.pk])
            to_update = old + new
        model.objects.bulk_update(to_update, fields, batch_size=BATCH_SIZE)
        self.count(label, "created", len(new))
        self.count(label, "updated", len(old))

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


def sql_error(exc):
    args = exc.args
    if len(args) >= 2 and isinstance(args[1], bytes):
        return args[1].decode(errors="replace").split("DB-Lib error")[0].strip()
    return str(exc)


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
    """The old application stored timestamps in UTC without time zone information."""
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
