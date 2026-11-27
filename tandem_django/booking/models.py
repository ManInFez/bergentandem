import uuid

from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models

from .services.formatting import as_weight

TIME_SLOTS = ["10:00", "12:00", "14:00", "16:00", "18:00"]
TIME_SLOT_CHOICES = list(enumerate(TIME_SLOTS))


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email, password, **extra_fields):
        if not email:
            raise ValueError("An email address is required")
        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra_fields)

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_admin", True)
        return self._create_user(email, password, **extra_fields)


class User(AbstractUser):
    """A pilot / admin user. Passengers do not have accounts."""

    username = None
    first_name = None
    last_name = None
    email = models.EmailField("email", unique=True)
    name = models.CharField(max_length=200, blank=True)
    phone_number = models.CharField(max_length=32, blank=True)
    is_pilot = models.BooleanField("tandem pilot", default=False)
    is_admin = models.BooleanField("admin", default=False)
    email_notification = models.BooleanField(default=True)
    sms_notification = models.BooleanField(default=True)
    min_passenger_weight = models.PositiveIntegerField(null=True, blank=True)
    max_passenger_weight = models.PositiveIntegerField(null=True, blank=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["name"]

    objects = UserManager()

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name or self.email

    @property
    def is_validated(self):
        return self.is_admin or self.is_pilot

    def in_weight_range(self, passenger_weight):
        if passenger_weight is None:
            return True
        low = self.min_passenger_weight if self.min_passenger_weight is not None else float("-inf")
        high = self.max_passenger_weight if self.max_passenger_weight is not None else float("inf")
        return low <= passenger_weight <= high

    def format_weight_range(self):
        low, high = self.min_passenger_weight, self.max_passenger_weight
        if low is not None and high is not None:
            return f"{as_weight(low)} - {as_weight(high)}"
        if low is not None:
            return f"> {as_weight(low)}"
        if high is not None:
            return f"< {as_weight(high)}"
        return ""


class Booking(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    date_registered = models.DateTimeField(auto_now_add=True)
    booking_date = models.DateField(db_index=True)
    time_slot = models.PositiveSmallIntegerField(choices=TIME_SLOT_CHOICES, default=0)
    canceled = models.BooleanField(default=False)
    completed = models.BooleanField(default=False)
    passenger_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    passenger_weight = models.PositiveIntegerField(null=True, blank=True)
    passenger_name = models.CharField(max_length=200, blank=True)
    passenger_email = models.EmailField(blank=True)
    passenger_phone = models.CharField(max_length=32, blank=True)
    comment = models.TextField(blank=True)
    assigned_pilot = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name="assigned_bookings"
    )
    primary_booking = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="additional_bookings"
    )

    class Meta:
        ordering = ["-booking_date", "time_slot", "date_registered"]

    def __str__(self):
        return f"{self.booking_date:%d.%m.%Y} {self.time_display} {self.passenger_name}"

    @property
    def time_display(self):
        return TIME_SLOTS[self.time_slot] if 0 <= self.time_slot < len(TIME_SLOTS) else "Timeslot error"

    @property
    def date_string(self):
        return f"{self.booking_date:%d.%m.%Y} at {self.time_display}"

    @property
    def status(self):
        if self.canceled:
            return "Canceled"
        if self.completed:
            return "Completed"
        return "Registered"


class BookedPilot(models.Model):
    """History of pilots assigned to a booking (only one is active at a time)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="booked_pilots")
    pilot = models.ForeignKey(User, on_delete=models.CASCADE, related_name="booked_flights")
    assigned_date = models.DateTimeField(auto_now_add=True)
    confirmed = models.BooleanField(default=False)
    canceled = models.BooleanField(default=False)


class BookingEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="events")
    event_date = models.DateTimeField(auto_now_add=True)
    event_message = models.TextField()
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["event_date"]


class PilotAvailability(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pilot = models.ForeignKey(User, on_delete=models.CASCADE, related_name="availabilities")
    date = models.DateField(db_index=True)
    time_slot = models.PositiveSmallIntegerField(choices=TIME_SLOT_CHOICES, default=0)

    class Meta:
        ordering = ["date", "time_slot"]
        constraints = [
            models.UniqueConstraint(fields=["pilot", "date", "time_slot"], name="unique_pilot_availability"),
        ]
        verbose_name_plural = "pilot availabilities"


class SentSmsMessage(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    booking = models.ForeignKey(
        Booking, null=True, blank=True, on_delete=models.SET_NULL, related_name="sms_messages"
    )
    recipient_number = models.CharField(max_length=32)
    message_text = models.TextField()
    sent_date = models.DateTimeField(auto_now_add=True)


class SentSmsMessagePart(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    message = models.ForeignKey(SentSmsMessage, on_delete=models.CASCADE, related_name="parts")
    gateway_message_id = models.CharField(max_length=255, blank=True, db_index=True)
    status_code = models.CharField(max_length=32, blank=True)
    status_text = models.TextField(blank=True)
    delivery_report_date = models.DateTimeField(null=True, blank=True)
    delivery_report_status = models.CharField(max_length=64, blank=True)
    delivery_report_error_code = models.CharField(max_length=64, blank=True)
