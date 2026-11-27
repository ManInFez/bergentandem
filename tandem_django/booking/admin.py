from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import BookedPilot, Booking, BookingEvent, PilotAvailability, SentSmsMessage, SentSmsMessagePart, User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    ordering = ["name", "email"]
    list_display = ["email", "name", "phone_number", "is_pilot", "is_admin", "is_active"]
    list_filter = ["is_pilot", "is_admin", "is_active", "is_staff"]
    search_fields = ["email", "name", "phone_number"]
    fieldsets = [
        (None, {"fields": ["email", "password"]}),
        ("Profile", {"fields": ["name", "phone_number", "min_passenger_weight", "max_passenger_weight"]}),
        ("Roles", {"fields": ["is_pilot", "is_admin", "is_active", "is_staff", "is_superuser"]}),
        ("Notifications", {"fields": ["email_notification", "sms_notification"]}),
    ]
    add_fieldsets = [(None, {"classes": ["wide"], "fields": ["email", "name", "password1", "password2"]})]


class BookingEventInline(admin.TabularInline):
    model = BookingEvent
    extra = 0


class BookedPilotInline(admin.TabularInline):
    model = BookedPilot
    extra = 0


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ["booking_date", "time_slot", "passenger_name", "assigned_pilot", "canceled", "completed"]
    list_filter = ["canceled", "completed", "booking_date"]
    search_fields = ["passenger_name", "passenger_email", "passenger_phone"]
    inlines = [BookedPilotInline, BookingEventInline]


@admin.register(PilotAvailability)
class PilotAvailabilityAdmin(admin.ModelAdmin):
    list_display = ["date", "time_slot", "pilot"]
    list_filter = ["date", "pilot"]


class SentSmsMessagePartInline(admin.TabularInline):
    model = SentSmsMessagePart
    extra = 0


@admin.register(SentSmsMessage)
class SentSmsMessageAdmin(admin.ModelAdmin):
    list_display = ["sent_date", "recipient_number", "message_text"]
    inlines = [SentSmsMessagePartInline]
