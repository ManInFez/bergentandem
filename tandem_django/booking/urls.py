from django.contrib.auth import views as auth_views
from django.urls import path
from django.views.generic import RedirectView

from .forms import PasswordResetForm
from .views import accounts, public, staff

urlpatterns = [
    path("", public.home, name="home"),
    path("faq/", public.faq, name="faq"),
    path("contact/", public.contact, name="contact"),
    path("booking/", public.booking, name="booking"),
    path("booking/confirm/", public.booking_confirm, name="booking_confirm"),
    # Nexmo delivery receipt webhook (same path as the original application).
    path("DeliveryReport/", public.delivery_report, name="delivery_report"),
    path("DeliveryReport", public.delivery_report),

    path("overview/", staff.overview, name="overview"),
    path("bookings/", staff.booking_list, name="booking_list"),
    path("bookings/create/", staff.booking_create, name="booking_create"),
    path("bookings/pilot-selector/", staff.pilot_selector, name="pilot_selector"),
    path("bookings/<uuid:pk>/", staff.booking_details, name="booking_details"),
    path("bookings/<uuid:pk>/edit/", staff.booking_edit, name="booking_edit"),
    path("bookings/<uuid:pk>/cancel/", staff.booking_cancel, name="booking_cancel"),
    path("bookings/<uuid:pk>/assign-pilot/", staff.booking_assign_pilot, name="booking_assign_pilot"),
    path("bookings/<uuid:pk>/message/", staff.booking_add_message, name="booking_add_message"),
    path("bookings/<uuid:pk>/complete/", staff.booking_complete, name="booking_complete"),
    # Links in notifications sent by the original application.
    path("BookingAdmin/Details/<uuid:pk>", RedirectView.as_view(pattern_name="booking_details")),

    path("availability/", staff.pilot_availability, name="pilot_availability"),
    path("availability/set/", staff.set_availability, name="set_availability"),
    path("availability/overview/", staff.availability_overview, name="availability_overview"),

    path("reports/completed/", staff.report_completed, name="report_completed"),
    path("reports/by-pilot/", staff.report_by_pilot, name="report_by_pilot"),
    path("reports/mine/", staff.report_mine, name="report_mine"),

    path("users/", staff.user_list, name="user_list"),
    path("users/<int:pk>/edit/", staff.user_edit, name="user_edit"),
    path("users/delete/", staff.user_delete, name="user_delete"),
    path("import/", staff.data_import, name="data_import"),

    path("account/login/", auth_views.LoginView.as_view(template_name="booking/accounts/login.html"), name="login"),
    path("account/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("account/register/", accounts.register, name="register"),
    path("account/manage/", accounts.manage, name="manage"),
    path("account/password/change/", auth_views.PasswordChangeView.as_view(template_name="booking/accounts/password_change.html"), name="password_change"),
    path("account/password/change/done/", auth_views.PasswordChangeDoneView.as_view(
        template_name="booking/accounts/message.html", extra_context={"title": "Password changed", "text": "Your password has been changed."}),
         name="password_change_done"),
    path("account/password/reset/", auth_views.PasswordResetView.as_view(
        template_name="booking/accounts/password_reset.html", form_class=PasswordResetForm), name="password_reset"),
    path("account/password/reset/done/", auth_views.PasswordResetDoneView.as_view(
        template_name="booking/accounts/message.html", extra_context={"title": "Forgot password confirmation", "text": "Please check your email to reset your password."}), name="password_reset_done"),
    path("account/password/reset/<uidb64>/<token>/", auth_views.PasswordResetConfirmView.as_view(template_name="booking/accounts/password_reset_confirm.html"),
         name="password_reset_confirm"),
    path("account/password/reset/complete/", auth_views.PasswordResetCompleteView.as_view(
        template_name="booking/accounts/message.html", extra_context={"title": "Password reset", "text": "Your password has been reset. You can now log in."}),
         name="password_reset_complete"),
]
