import json
from datetime import timedelta
from types import SimpleNamespace

from django.contrib.auth.hashers import make_password
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import BookedPilot, Booking, PilotAvailability, SentSmsMessage, User
from .services.booking_service import assign_new_pilots, find_available_pilots, set_pilot
from .services.content import get_content
from .services.passenger_assignment import max_pilot_matching


def make_user(email, **kwargs):
    kwargs.setdefault("name", email.split("@")[0].title())
    kwargs.setdefault("phone_number", "4799999999")
    return User.objects.create_user(email=email, password="secret123", **kwargs)


class PassengerAssignmentTests(TestCase):
    def test_matching_respects_weight_ranges(self):
        light_only = SimpleNamespace(in_weight_range=lambda w: w <= 80)
        any_weight = SimpleNamespace(in_weight_range=lambda w: True)
        # The heavy passenger needs the unrestricted pilot, so both can only fly with the right pairing.
        self.assertEqual(max_pilot_matching([any_weight, light_only], [100, 70]), 2)
        self.assertEqual(max_pilot_matching([light_only, light_only], [100, 70]), 1)
        self.assertEqual(max_pilot_matching([], [70]), 0)


class PilotAssignmentTests(TestCase):
    def setUp(self):
        self.day = timezone.localdate() + timedelta(days=7)
        self.busy = make_user("busy@example.com", is_pilot=True)
        self.idle = make_user("idle@example.com", is_pilot=True)
        self.light = make_user("light@example.com", is_pilot=True, max_passenger_weight=80)
        for pilot in (self.busy, self.idle, self.light):
            PilotAvailability.objects.create(pilot=pilot, date=self.day, time_slot=1)

    def test_priority_prefers_pilots_with_fewer_recent_paid_flights(self):
        earlier = Booking.objects.create(booking_date=self.day - timedelta(days=3), time_slot=0, passenger_fee=1700)
        set_pilot(earlier, self.busy)
        priorities = {ap.pilot: ap.priority for ap in find_available_pilots(self.day, 1)}
        self.assertEqual(priorities[self.busy], 1)
        self.assertEqual(priorities[self.idle], 0)

    def test_pilot_booked_in_slot_is_not_available(self):
        other = Booking.objects.create(booking_date=self.day, time_slot=1, passenger_fee=0)
        set_pilot(other, self.idle)
        available = [ap.pilot for ap in find_available_pilots(self.day, 1)]
        self.assertNotIn(self.idle, available)

    def test_group_gets_distinct_pilots_within_weight_range(self):
        heavy = Booking.objects.create(booking_date=self.day, time_slot=1, passenger_weight=100, passenger_fee=1700)
        light = Booking.objects.create(booking_date=self.day, time_slot=1, passenger_weight=60, passenger_fee=1700)
        third = Booking.objects.create(booking_date=self.day, time_slot=1, passenger_weight=60, passenger_fee=1700)
        fourth = Booking.objects.create(booking_date=self.day, time_slot=1, passenger_weight=60, passenger_fee=1700)
        assigned = assign_new_pilots([heavy, light, third, fourth])
        self.assertEqual(len(assigned), 3)
        self.assertEqual(len(set(assigned)), 3)
        heavy.refresh_from_db()
        fourth.refresh_from_db()
        self.assertNotEqual(heavy.assigned_pilot, self.light)
        self.assertIsNone(fourth.assigned_pilot)

    def test_reassignment_cancels_previous_pilot(self):
        booking = Booking.objects.create(booking_date=self.day, time_slot=1, passenger_fee=1700)
        set_pilot(booking, self.busy)
        set_pilot(booking, self.idle)
        self.assertEqual(BookedPilot.objects.filter(booking=booking, canceled=False).get().pilot, self.idle)


@override_settings(NEXMO_ENABLE=False)
class PublicBookingTests(TestCase):
    def setUp(self):
        self.day = timezone.localdate() + timedelta(days=5)
        for email in ("a@example.com", "b@example.com"):
            PilotAvailability.objects.create(pilot=make_user(email, is_pilot=True), date=self.day, time_slot=2)

    def post(self, **data):
        base = {"passenger_name": ["Ola", "Kari"], "passenger_weight": ["80", "60"]}
        base.update(data)
        return self.client.post(reverse("booking"), base)

    def test_full_wizard_creates_linked_bookings_with_pilots(self):
        response = self.post(stage="0", action="next")
        self.assertEqual(response.context["stage"], 1)
        day = next(d for w in response.context["weeks"] for d in w if d["date"] == self.day)
        self.assertTrue(day["slots"][2]["ok"])
        self.assertFalse(day["slots"][0]["ok"])

        response = self.post(stage="1", action="next", date=self.day.isoformat(), time_slot="2")
        self.assertEqual(response.context["stage"], 2)

        response = self.post(stage="2", action="next", date=self.day.isoformat(), time_slot="2",
                             name="Ola Nordmann", phone_number="99887766", email="ola@example.com")
        self.assertRedirects(response, reverse("booking_confirm"))
        bookings = Booking.objects.order_by("date_registered")
        self.assertEqual(bookings.count(), 2)
        primary, extra = bookings
        self.assertEqual(extra.primary_booking, primary)
        self.assertEqual(primary.passenger_phone, "4799887766")
        self.assertNotEqual(primary.assigned_pilot, extra.assigned_pilot)
        self.assertIsNotNone(primary.assigned_pilot)
        self.assertTrue(SentSmsMessage.objects.filter(recipient_number="4799887766").exists())

    def test_missing_weight_returns_to_passenger_stage(self):
        response = self.post(stage="0", action="next", passenger_weight=["80", ""])
        self.assertEqual(response.context["stage"], 0)
        self.assertIn("Please enter the weight of each passenger", response.context["errors"])

    def test_past_date_is_rejected(self):
        past = (timezone.localdate() - timedelta(days=1)).isoformat()
        response = self.post(stage="1", action="next", date=past, time_slot="0")
        self.assertEqual(response.context["stage"], 1)
        self.assertFalse(Booking.objects.exists())

    def test_invalid_phone_stays_on_contact_stage(self):
        response = self.post(stage="2", action="next", date=self.day.isoformat(), time_slot="2",
                             name="Ola", phone_number="12")
        self.assertEqual(response.context["stage"], 2)
        self.assertFalse(Booking.objects.exists())


class LanguageTests(TestCase):
    def test_language_prefix_selects_content_and_is_remembered(self):
        self.assertContains(self.client.get("/en/contact/"), "Contact us")
        self.assertContains(self.client.get("/contact/"), "Contact us")
        self.assertContains(self.client.get("/NO/"), "Kontakt oss")


class ConfigurableFeeTests(TestCase):
    def setUp(self):
        get_content.cache_clear()
        self.addCleanup(get_content.cache_clear)

    @override_settings(BOOKING_COORDINATOR={"name": "C", "phone_number": "1", "email": "c@example.com",
                                            "default_passenger_fee": 1850, "video_fee": 350})
    def test_booking_page_and_faq_use_configured_fees(self):
        booking_page = self.client.get("/en/booking/")
        self.assertContains(booking_page, "1850,-")
        self.assertContains(booking_page, "350,-")
        faq = self.client.get("/en/faq/")
        self.assertContains(faq, "Standard fee is 1850 NOK")
        self.assertContains(faq, "an extra 350 NOK")
        self.assertNotContains(faq, "{passenger_fee}")


class StaffTests(TestCase):
    def setUp(self):
        self.day = timezone.localdate() + timedelta(days=3)
        self.admin = make_user("admin@example.com", is_admin=True, is_pilot=True)
        self.pilot = make_user("pilot@example.com", is_pilot=True)
        self.other = make_user("other@example.com", is_pilot=True)
        self.booking = Booking.objects.create(booking_date=self.day, time_slot=0, passenger_name="Ola",
                                              passenger_fee=1700, passenger_phone="4799887766")
        set_pilot(self.booking, self.pilot)

    def test_unapproved_user_is_denied(self):
        self.client.force_login(make_user("new@example.com"))
        self.assertEqual(self.client.get(reverse("overview")).status_code, 403)

    def test_only_assigned_pilot_or_admin_can_cancel(self):
        url = reverse("booking_cancel", args=[self.booking.id])
        self.client.force_login(self.other)
        self.client.post(url, {"cancel_message": "wind", "notify_passenger": "on"})
        self.booking.refresh_from_db()
        self.assertFalse(self.booking.canceled)

        self.client.force_login(self.pilot)
        self.client.post(url, {"cancel_message": "wind", "notify_passenger": "on"})
        self.booking.refresh_from_db()
        self.assertTrue(self.booking.canceled)
        self.assertFalse(self.booking.booked_pilots.filter(canceled=False).exists())

    def test_new_availability_assigns_waiting_booking(self):
        waiting = Booking.objects.create(booking_date=self.day, time_slot=3, passenger_name="Kari", passenger_fee=1700)
        self.client.force_login(self.other)
        payload = [{"date": self.day.isoformat(), "time_slot": 3, "available": True}]
        response = self.client.post(reverse("set_availability"), json.dumps(payload), content_type="application/json")
        self.assertEqual(response.status_code, 200)
        waiting.refresh_from_db()
        self.assertEqual(waiting.assigned_pilot, self.other)

    def test_pilot_cannot_set_availability_for_others(self):
        self.client.force_login(self.other)
        payload = [{"date": self.day.isoformat(), "time_slot": 1, "available": True, "pilot_id": self.pilot.id}]
        response = self.client.post(reverse("set_availability"), json.dumps(payload), content_type="application/json")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(PilotAvailability.objects.exists())

    def test_admin_can_delete_multiple_users_but_not_self(self):
        url = reverse("user_delete")
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(url, {"ids": [self.pilot.pk]}).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.get(url, {"ids": [self.pilot.pk, self.other.pk, self.admin.pk]})
        self.assertEqual([u.pk for u in response.context["users"]], [self.other.pk, self.pilot.pk])
        self.assertEqual(response.context["assigned_bookings"], 1)
        self.assertTrue(User.objects.filter(pk=self.pilot.pk).exists())  # GET only confirms
        response = self.client.post(url, {"ids": [self.pilot.pk, self.other.pk, self.admin.pk]})
        self.assertRedirects(response, reverse("user_list"))
        self.assertEqual(list(User.objects.values_list("pk", flat=True)), [self.admin.pk])
        self.booking.refresh_from_db()
        self.assertIsNone(self.booking.assigned_pilot)

    def test_all_pages_render_for_admin(self):
        PilotAvailability.objects.create(pilot=self.other, date=self.day, time_slot=0)
        self.client.force_login(self.admin)
        pk = self.booking.id
        urls = [
            reverse("home"), reverse("faq"), reverse("contact"), reverse("booking"), reverse("booking_confirm"),
            reverse("overview"), reverse("booking_list"), reverse("booking_create"),
            reverse("booking_create") + f"?clone={pk}", reverse("pilot_selector") + f"?date={self.day}",
            reverse("booking_details", args=[pk]), reverse("booking_edit", args=[pk]),
            reverse("booking_cancel", args=[pk]), reverse("booking_assign_pilot", args=[pk]),
            reverse("booking_complete", args=[pk]), reverse("pilot_availability"),
            reverse("pilot_availability") + f"?user={self.pilot.pk}", reverse("availability_overview"),
            reverse("report_completed"), reverse("report_by_pilot"), reverse("report_mine"),
            reverse("user_list"), reverse("user_edit", args=[self.pilot.pk]), reverse("user_delete") + f"?ids={self.pilot.pk}",
            reverse("manage"),
            reverse("password_change"),
            reverse("data_import"),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertIn(self.client.get(url).status_code, (200, 302))
        self.client.logout()
        for url in (reverse("login"), reverse("register"), reverse("password_reset")):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)


class PasswordResetTests(TestCase):
    def test_reset_email_sent_to_user_without_usable_password(self):
        from django.core import mail

        user = User(email="imported@example.com", name="Imported")
        user.set_unusable_password()
        user.save()
        self.client.post(reverse("password_reset"), {"email": "IMPORTED@example.com"})
        self.assertEqual([m.to for m in mail.outbox], [["imported@example.com"]])


class DataImportTests(TestCase):
    BOOKING_ID = "ce29d356c5da43f89b77444ad466dec3"

    def setUp(self):
        self.admin = make_user("admin@example.com", is_admin=True)
        self.existing = make_user("pilot@example.com")
        self.client.force_login(self.admin)

    def make_sqlite(self):
        """A database with (a subset of) the tables of this application, as SQLite stores them."""
        import os
        import sqlite3
        import tempfile

        fd, path = tempfile.mkstemp(suffix=".sqlite3")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        conn = sqlite3.connect(path)
        conn.executescript(f"""
            CREATE TABLE booking_user (id integer, password text, is_active bool, email text, name text,
                                       is_pilot bool, is_admin bool);
            INSERT INTO booking_user VALUES (7, 'other-hash', 1, 'PILOT@example.com', 'Old Name', 1, 0),
                                            (9, '{make_password("imported123")}', 0, 'new@example.com', 'New', 1, 1);
            CREATE TABLE booking_booking (id char(32), date_registered datetime, booking_date date, time_slot int,
                                          passenger_fee decimal, passenger_name text, assigned_pilot_id int,
                                          primary_booking_id char(32));
            INSERT INTO booking_booking VALUES ('{self.BOOKING_ID}', '2020-05-14 19:18:26.975289', '2020-06-06', 2,
                                                1700, 'Ola', 7, NULL);
            CREATE TABLE booking_bookingevent (id char(32), event_date datetime, event_message text,
                                               booking_id char(32), user_id int);
            INSERT INTO booking_bookingevent VALUES ('87e970fa09c74164a38cb0aabfb6ba91', '2020-05-14 19:18:27',
                                                     'Assigned', '{self.BOOKING_ID}', 9);
        """)
        conn.commit()
        conn.close()
        return path

    def upload(self, path, dry_run=False):
        with open(path, "rb") as f:
            data = {"database": f, **({"dry_run": "on"} if dry_run else {})}
            return self.client.post(reverse("data_import"), data)

    def test_upload_imports_records_and_maps_users_by_email(self):
        path = self.make_sqlite()
        self.assertContains(self.upload(path, dry_run=True), "nothing was saved")
        self.assertFalse(Booking.objects.exists())

        self.assertContains(self.upload(path), "Imported")
        booking = Booking.objects.get(pk=self.BOOKING_ID)
        self.assertEqual(booking.assigned_pilot, self.existing)
        self.assertEqual(booking.date_registered.isoformat(), "2020-05-14T19:18:26.975289+00:00")
        self.assertEqual(booking.events.get().user.email, "new@example.com")
        self.existing.refresh_from_db()
        self.assertTrue(self.existing.check_password("secret123"))
        self.assertEqual(self.existing.name, "Pilot")
        self.assertTrue(self.existing.is_pilot)
        new = User.objects.get(email="new@example.com")
        self.assertTrue(new.check_password("imported123"))
        self.assertFalse(new.is_active)

        response = self.upload(path)
        self.assertEqual(response.context["counts"]["Bookings"], {"created": 0, "updated": 0, "unchanged": 1, "skipped": 0})

    def test_invalid_file_and_non_admin_are_rejected(self):
        response = self.client.post(reverse("data_import"), {"database": SimpleUploadedFile("db.sqlite3", b"nope")})
        self.assertContains(response, "not an SQLite database")
        self.client.force_login(self.existing)
        self.assertEqual(self.client.get(reverse("data_import")).status_code, 403)


class StaticReferenceTests(TestCase):
    def test_every_static_file_used_in_templates_exists(self):
        import re
        from pathlib import Path

        from django.contrib.staticfiles import finders

        templates = Path(__file__).resolve().parent / "templates"
        pattern = re.compile(r"""{%\s*static\s+['"]([^'"]+)['"]""")
        referenced = {m for t in templates.rglob("*.html") for m in pattern.findall(t.read_text())}
        self.assertTrue(referenced)
        self.assertEqual([p for p in sorted(referenced) if not finders.find(p)], [])
