from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from ..forms import AccountSettingsForm, RegisterForm


def register(request):
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        messages.info(request, "Your account has been created. An admin must approve you as a pilot "
                               "before you get access to bookings.")
        return redirect("home")
    return render(request, "booking/accounts/register.html", {"form": form})


@login_required
def manage(request):
    form = AccountSettingsForm(request.POST or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Your settings have been saved.")
        return redirect("manage")
    return render(request, "booking/accounts/manage.html", {"form": form})
