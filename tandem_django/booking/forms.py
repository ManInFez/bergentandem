from django import forms
from django.contrib.auth import password_validation
from django.contrib.auth.forms import PasswordResetForm as DjangoPasswordResetForm

from .models import TIME_SLOT_CHOICES, Booking, User
from .services.sms import format_phone_number

DATE_WIDGET = forms.DateInput(attrs={"type": "date", "class": "form-control"}, format="%Y-%m-%d")


class BootstrapMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, (forms.CheckboxInput, forms.HiddenInput)):
                continue
            widget.attrs.setdefault("class", "form-control")


class PasswordResetForm(DjangoPasswordResetForm):
    """Unlike Django's form, also emails users without a usable password (e.g. users from the data import),
    since resetting is the only way for them to set one."""

    def get_users(self, email):
        return User.objects.filter(email__iexact=email, is_active=True)


def clean_phone(value, required=False):
    if not value:
        if required:
            raise forms.ValidationError("Please enter a valid phone number")
        return ""
    formatted = format_phone_number(value)
    if not formatted:
        raise forms.ValidationError("Please enter a valid phone number")
    return formatted


class RegisterForm(BootstrapMixin, forms.ModelForm):
    password1 = forms.CharField(label="Password", widget=forms.PasswordInput)
    password2 = forms.CharField(label="Confirm password", widget=forms.PasswordInput)

    class Meta:
        model = User
        fields = ["name", "email", "phone_number"]
        labels = {"phone_number": "Phone number"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].required = True
        self.fields["phone_number"].required = True

    def clean_phone_number(self):
        return clean_phone(self.cleaned_data.get("phone_number"), required=True)

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("password1"), cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "The password and confirmation password do not match.")
        elif p1:
            try:
                password_validation.validate_password(p1, self.instance)
            except forms.ValidationError as error:
                self.add_error("password1", error)
        return cleaned

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password1"])
        if commit:
            user.save()
        return user


class AccountSettingsForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = User
        fields = ["email_notification", "sms_notification", "min_passenger_weight", "max_passenger_weight"]
        labels = {
            "email_notification": "Receive e-mail notifications",
            "sms_notification": "Receive SMS notifications",
            "min_passenger_weight": "Min passenger weight",
            "max_passenger_weight": "Max passenger weight",
        }

    def clean(self):
        cleaned = super().clean()
        # Pilots must receive notifications through at least one channel.
        if not cleaned.get("email_notification"):
            cleaned["sms_notification"] = True
        return cleaned


class UserEditForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = User
        fields = ["name", "email", "phone_number", "is_pilot", "is_admin",
                  "min_passenger_weight", "max_passenger_weight", "is_active"]
        labels = {"phone_number": "Phone", "is_active": "Active (can log in)"}

    def clean_phone_number(self):
        return clean_phone(self.cleaned_data.get("phone_number"))


class CreateBookingForm(BootstrapMixin, forms.Form):
    booking_date = forms.DateField(label="Booking date", widget=DATE_WIDGET)
    time_slot = forms.TypedChoiceField(label="Time", choices=TIME_SLOT_CHOICES, coerce=int)
    pilot = forms.ModelChoiceField(
        label="Pilot", queryset=User.objects.filter(is_pilot=True, is_active=True), required=False,
        empty_label="Choose from available pilots",
    )
    passenger_name = forms.CharField(label="Passenger name", max_length=200)
    passenger_weight = forms.IntegerField(label="Passenger weight", required=False, min_value=1, max_value=300)
    passenger_phone = forms.CharField(label="Phone number", required=False, max_length=32)
    passenger_email = forms.EmailField(label="Email", required=False)
    passenger_fee = forms.IntegerField(label="Passenger fee", min_value=0,
                                       help_text="The fee the passenger pays for the flight")
    comment = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False)
    notify_passenger = forms.BooleanField(label="Send notification to passenger", required=False)
    notify_pilot = forms.BooleanField(label="Send notification to pilot", required=False)
    primary_booking_id = forms.UUIDField(required=False, widget=forms.HiddenInput)

    def clean_passenger_phone(self):
        return clean_phone(self.cleaned_data.get("passenger_phone"))


class EditBookingForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Booking
        fields = ["booking_date", "time_slot", "passenger_name", "passenger_weight",
                  "passenger_phone", "passenger_email", "passenger_fee"]
        widgets = {"booking_date": DATE_WIDGET}
        labels = {"time_slot": "Time"}

    def clean_passenger_phone(self):
        return clean_phone(self.cleaned_data.get("passenger_phone"))


class CancelBookingForm(BootstrapMixin, forms.Form):
    cancel_message = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Please enter reason to cancel flight"}),
    )
    notify_passenger = forms.BooleanField(label="Send message to passenger", required=False, initial=True)


class AssignPilotForm(BootstrapMixin, forms.Form):
    new_pilot_message = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Please enter a reason to assign a new pilot"}),
    )
    new_pilot = forms.ModelChoiceField(queryset=User.objects.filter(is_pilot=True, is_active=True), required=False)
    notify_passenger = forms.BooleanField(label="Send message to passenger", required=False, initial=True)


class AddMessageForm(BootstrapMixin, forms.Form):
    event_message = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Type message to add to booking"}),
    )
    send_to_passenger = forms.BooleanField(label="Send message to passenger", required=False, initial=True)


class CompleteBookingForm(BootstrapMixin, forms.Form):
    passenger_fee = forms.IntegerField(label="Passenger fee", min_value=0)


class DataImportForm(BootstrapMixin, forms.Form):
    database = forms.FileField(label="SQLite database file", help_text="For example db.sqlite3")
    dry_run = forms.BooleanField(label="Dry run (show what would be imported without saving)", required=False, initial=True)


class ContactInfoForm(forms.Form):
    name = forms.CharField(max_length=200, error_messages={"required": "Please enter your name"})
    phone_number = forms.CharField(max_length=32, error_messages={"required": "Please enter a valid phone number"})
    email = forms.EmailField(required=False, error_messages={"invalid": "Please enter a valid email address"})
    comment = forms.CharField(required=False, widget=forms.Textarea)

    def clean_phone_number(self):
        return clean_phone(self.cleaned_data.get("phone_number"), required=True)
