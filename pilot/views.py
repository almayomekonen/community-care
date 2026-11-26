from __future__ import annotations

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_POST

from accounts.permissions import role_required
from accounts.ratelimit import ratelimit

from .models import ConcernReport, Membership, PilotGroup
from .services import PilotError, create_invitation, file_concern, redeem_invitation, request_membership


class InvitationCodeForm(forms.Form):
    code = forms.CharField(label=_("קוד הזמנה"), max_length=24, widget=forms.TextInput(attrs={"dir": "ltr", "autocomplete": "off"}))


@role_required("parent", "caregiver")
@ratelimit("join_group", limit=10, window_seconds=900)
@require_http_methods(["GET", "POST"])
def join(request):
    user = request.user
    if not user.email_verified:
        messages.info(request, _("יש לאמת תחילה את כתובת הדוא״ל."))
        return redirect("accounts:verify_email")
    form = InvitationCodeForm(request.POST if request.POST.get("action") == "code" else None)
    if request.method == "POST":
        try:
            if request.POST.get("action") == "code" and form.is_valid():
                redeem_invitation(user, form.cleaned_data["code"])
                messages.success(request, _("הצטרפת לקהילה."))
                return redirect("home")
            if request.POST.get("action") == "request":
                group = get_object_or_404(PilotGroup, pk=request.POST.get("group"), is_active=True)
                request_membership(user, group)
                messages.info(request, _("הבקשה נשלחה לאישור צוות הפיילוט."))
                return redirect("pilot:join")
        except PilotError as exc:
            messages.error(request, str(exc))
    memberships = user.memberships.select_related("group")
    joined = {m.group_id for m in memberships}
    return render(request, "pilot/join.html", {
        "form": form, "memberships": memberships, "groups": PilotGroup.objects.filter(is_active=True).exclude(pk__in=joined),
    })


class ConcernForm(forms.Form):
    category = forms.ChoiceField(label=_("מה סוג הבעיה?"), choices=ConcernReport.Category.choices, widget=forms.RadioSelect)
    details = forms.CharField(
        label=_("מה קרה?"), max_length=1000, widget=forms.Textarea(attrs={"rows": 5}),
        help_text=_("תארו בקצרה. בלי שמות ילדים, כתובות או מידע רפואי."),
    )


@role_required("parent", "caregiver")
@ratelimit("concern", limit=10, window_seconds=3600)
@require_http_methods(["GET", "POST"])
def report_concern(request):
    """Report a problem to the pilot team, optionally about a specific request the user is part of."""
    from care.services import visible_request_or_none

    about_request = None
    raw = request.POST.get("request") or request.GET.get("request")
    if raw and raw.isdigit():
        about_request = visible_request_or_none(request.user, int(raw))
        if about_request is None or request.user.pk not in (about_request.parent_id, about_request.caregiver_id):
            raise PermissionDenied
    form = ConcernForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            file_concern(request.user, category=form.cleaned_data["category"], details=form.cleaned_data["details"], request=about_request)
        except PilotError as exc:
            form.add_error(None, str(exc))
        else:
            return render(request, "pilot/concern_sent.html", {"about_request": about_request})
    return render(request, "pilot/concern_form.html", {"form": form, "about_request": about_request})


def _coordinated_groups(user):
    return PilotGroup.objects.filter(memberships__user=user, memberships__is_coordinator=True, memberships__status=Membership.Status.ACTIVE)


@role_required("coordinator")
def coordinator(request):
    """Restricted view: names and membership status only. No documents, requests or contact details."""
    groups = _coordinated_groups(request.user).prefetch_related("memberships__user", "invitations")
    return render(request, "pilot/coordinator.html", {"groups": groups})


@role_required("coordinator")
@ratelimit("coordinator_invite", limit=20, window_seconds=3600)
@require_POST
def coordinator_invite(request, group_id: int):
    group = _coordinated_groups(request.user).filter(pk=group_id).first()
    if group is None:
        raise PermissionDenied
    try:
        create_invitation(request.user, group, request.POST.get("role", ""), max_uses=1)
        messages.success(request, _("נוצרה הזמנה חדשה."))
    except PilotError as exc:
        messages.error(request, str(exc))
    return redirect("pilot:coordinator")


