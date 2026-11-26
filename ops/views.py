"""Pilot administration. Every view requires a pilot administrator; every change is audited.

There is deliberately no "log in as user" (impersonation) feature in this build.
"""

from __future__ import annotations

import csv

from django.contrib import messages
from django.db.models import Count, Q
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts import services as account_services
from accounts.models import CaregiverProfile, User, VerificationDocument, VerificationStatus
from accounts.permissions import pilot_admin_required
from accounts.ratelimit import client_ip
from accounts.services import ADMIN_TRANSITIONS
from care import services as care_services
from care.models import CareRequest
from integrations.maps import maps_status
from integrations.notifications import get_notification_provider
from integrations.video import video_status
from pilot import services as pilot_services
from pilot.models import AuditEvent, ConcernReport, FeatureFlag, Invitation, Membership, PilotConfiguration, PilotGroup
from pilot.services import PilotError, audit


def _guard(request, func, success: str = ""):
    try:
        func()
        if success:
            messages.success(request, success)
    except PilotError as exc:
        messages.error(request, str(exc))


@pilot_admin_required
def dashboard(request):
    care_services.expire_due()
    flags = pilot_services.all_flags()
    return render(request, "ops/dashboard.html", {
        "flags": [(key, label, flags[key]) for key, label in FeatureFlag.Key.choices],
        "config": PilotConfiguration.load(),
        "counts": {
            "review_queue": CaregiverProfile.objects.filter(verification_status__in=[VerificationStatus.SUBMITTED, VerificationStatus.NEEDS_REVIEW]).count(),
            "pending_members": Membership.objects.filter(status=Membership.Status.PENDING).count(),
            "open_requests": CareRequest.objects.filter(status__in=[CareRequest.Status.SENT, CareRequest.Status.ACCEPTED]).count(),
            "completed": CareRequest.objects.filter(status=CareRequest.Status.DRY_RUN_COMPLETED).count(),
            "concerns": ConcernReport.objects.exclude(status=ConcernReport.Status.CLOSED).count(),
            "intro_waiting": CareRequest.objects.filter(status=CareRequest.Status.ACCEPTED, intro_requested_at__isnull=False, video_meeting__isnull=True).count(),
        },
        "integrations": {"maps": maps_status(), "video": video_status(), "notifications": get_notification_provider().name},
        "seen_address": client_ip(request),
    })


@pilot_admin_required
@require_POST
def kill_switch(request):
    active = request.POST.get("active") == "1"
    pilot_services.set_kill_switch(request.user, active, request.POST.get("reason", ""))
    messages.warning(request, _("מתג החירום הופעל: איתור ובקשות חדשות מושבתים.") if active else _("מתג החירום כובה."))
    return redirect("ops:dashboard")


@pilot_admin_required
@require_POST
def flag_set(request):
    _guard(request, lambda: pilot_services.set_flag(request.user, request.POST.get("key", ""), request.POST.get("enabled") == "1"), _("ההגדרה עודכנה."))
    return redirect("ops:dashboard")


@pilot_admin_required
@require_POST
def config_update(request):
    config = PilotConfiguration.load()
    try:
        expiry, retention = int(request.POST["request_expiry_minutes"]), int(request.POST["retention_days"])
        version = request.POST["consent_version"].strip()[:20]
        if not (5 <= expiry <= 1440 and 7 <= retention <= 730 and version):
            raise ValueError
    except (KeyError, ValueError):
        messages.error(request, _("ערכים לא תקינים."))
        return redirect("ops:dashboard")
    changed_version = version != config.consent_version
    config.request_expiry_minutes, config.retention_days, config.consent_version = expiry, retention, version
    config.save(update_fields=["request_expiry_minutes", "retention_days", "consent_version"])
    audit(request.user, "config.updated", request_expiry_minutes=expiry, retention_days=retention, consent_version=version)
    messages.success(request, _("ההגדרות נשמרו.") + (" " + _("גרסת ההסכמה השתנתה: כל המשתתפים יתבקשו לאשר מחדש.") if changed_version else ""))
    return redirect("ops:dashboard")


# --- caregivers -------------------------------------------------------------------
@pilot_admin_required
def caregivers(request):
    status = request.GET.get("status", "queue")
    profiles = CaregiverProfile.objects.select_related("user", "area").order_by("-updated_at")
    if status == "queue":
        profiles = profiles.filter(verification_status__in=[VerificationStatus.SUBMITTED, VerificationStatus.NEEDS_REVIEW])
    elif status in VerificationStatus.values:
        profiles = profiles.filter(verification_status=status)
    return render(request, "ops/caregivers.html", {"profiles": profiles[:200], "status": status, "statuses": VerificationStatus.choices})


@pilot_admin_required
def caregiver_detail(request, pk: int):
    profile = get_object_or_404(CaregiverProfile.objects.select_related("user", "area"), pk=pk)
    if request.method == "POST":
        to_status, note, checks = request.POST.get("to_status", ""), request.POST.get("note", ""), request.POST.getlist("checks")
        seen = request.POST.get("fingerprint", "")  # what the reviewer was looking at when they decided
        _guard(request, lambda: account_services.set_verification_status(profile, to_status, request.user, note, checks, fingerprint=seen), _("הסטטוס עודכן."))
        return redirect("ops:caregiver_detail", pk=pk)
    labels = dict(VerificationStatus.choices)
    return render(request, "ops/caregiver_detail.html", {
        "profile": profile, "reviews": profile.reviews.select_related("actor"), "documents": profile.documents.all(),
        "next_statuses": [(s, labels[s]) for s in VerificationStatus.values if s in ADMIN_TRANSITIONS[profile.verification_status]],
        "memberships": profile.user.memberships.select_related("group"), "review": account_services.review_summary(profile),
        "fingerprint": account_services.review_fingerprint(profile),
    })


@pilot_admin_required
def document_download(request, pk: int):
    document = get_object_or_404(VerificationDocument, pk=pk)
    audit(request.user, "verification.document_viewed", document)
    response = FileResponse(document.file.open("rb"), as_attachment=True, filename=f"document-{document.pk}.{document.file.name.rsplit('.', 1)[-1]}")
    response["Cache-Control"] = "no-store"
    return response


@pilot_admin_required
@require_POST
def document_delete(request, pk: int):
    document = get_object_or_404(VerificationDocument, pk=pk)
    caregiver_pk = document.caregiver_id
    audit(request.user, "verification.document_deleted", document)
    document.file.delete(save=False)
    document.delete()
    messages.info(request, _("המסמך נמחק."))
    return redirect("ops:caregiver_detail", pk=caregiver_pk)


# --- users --------------------------------------------------------------------------
@pilot_admin_required
def users(request):
    role = request.GET.get("role", "")
    people = User.objects.filter(is_active=True).order_by("-date_joined")
    if role in User.Role.values:
        people = people.filter(role=role)
    return render(request, "ops/users.html", {"people": people[:300], "role": role, "roles": User.Role.choices})


@pilot_admin_required
@require_POST
def user_suspend(request, pk: int):
    target = get_object_or_404(User, pk=pk)
    suspended = request.POST.get("suspended") == "1"
    _guard(request, lambda: account_services.set_suspended(target, suspended, request.user, request.POST.get("reason", "")),
           _("החשבון הושעה ובקשותיו הפתוחות בוטלו.") if suspended else _("ההשעיה הוסרה."))
    return redirect(request.POST.get("next") if request.POST.get("next", "").startswith("/ops/") else "ops:users")


# --- groups --------------------------------------------------------------------------
@pilot_admin_required
def groups(request):
    if request.method == "POST":
        name = request.POST.get("name", "").strip()[:120]
        if not name or PilotGroup.objects.filter(name=name).exists():
            messages.error(request, _("נדרש שם ייחודי לקבוצה."))
        else:
            group = PilotGroup.objects.create(name=name, description=request.POST.get("description", "").strip()[:250])
            audit(request.user, "group.created", group)
            return redirect("ops:group_detail", pk=group.pk)
    annotated = PilotGroup.objects.annotate(
        active_members=Count("memberships", filter=Q(memberships__status=Membership.Status.ACTIVE)),
        pending_members=Count("memberships", filter=Q(memberships__status=Membership.Status.PENDING)),
    ).order_by("name")
    return render(request, "ops/groups.html", {"groups": annotated})


@pilot_admin_required
def group_detail(request, pk: int):
    group = get_object_or_404(PilotGroup, pk=pk)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "invite":
            def make():
                pilot_services.create_invitation(request.user, group, request.POST.get("role", ""), max_uses=int(request.POST.get("max_uses") or 1))
            try:
                _guard(request, make, _("נוצרה הזמנה."))
            except ValueError:
                messages.error(request, _("ערכים לא תקינים."))
        elif action == "revoke":
            from django.utils import timezone

            invitation = get_object_or_404(Invitation, pk=request.POST.get("invitation"), group=group)
            invitation.revoked_at = timezone.now()
            invitation.save(update_fields=["revoked_at"])
            audit(request.user, "invitation.revoked", invitation)
        elif action == "membership":
            membership = get_object_or_404(Membership, pk=request.POST.get("membership"), group=group)
            _guard(request, lambda: pilot_services.set_membership_status(request.user, membership, request.POST.get("status", "")), _("החברות עודכנה."))
        elif action == "toggle_active":
            pilot_services.set_group_active(request.user, group, not group.is_active)
        elif action == "add_coordinator":
            person = User.objects.filter(email=request.POST.get("email", "").strip().lower(), role=User.Role.COORDINATOR, is_active=True).first()
            if person is None:
                messages.error(request, _("לא נמצא חשבון רכז/ת עם כתובת זו."))
            else:
                defaults = {"status": Membership.Status.ACTIVE, "is_coordinator": True}
                membership, _created = Membership.objects.update_or_create(user=person, group=group, defaults=defaults)
                audit(request.user, "group.coordinator_added", membership, group=group.pk)
        return redirect("ops:group_detail", pk=pk)
    return render(request, "ops/group_detail.html", {
        "group": group, "memberships": group.memberships.select_related("user").order_by("status", "-created_at"),
        "invitations": group.invitations.order_by("-created_at")[:50], "membership_statuses": Membership.Status.choices,
    })


# --- requests, audit, export ------------------------------------------------------------
@pilot_admin_required
def requests_overview(request):
    care_services.expire_due()
    status = request.GET.get("status", "")
    items = CareRequest.objects.select_related("parent", "caregiver", "group", "area")
    if status in CareRequest.Status.values:
        items = items.filter(status=status)
    summary = dict(CareRequest.objects.values_list("status").annotate(n=Count("id")))
    return render(request, "ops/requests.html", {
        "items": items[:200], "status": status, "statuses": [(v, label, summary.get(v, 0)) for v, label in CareRequest.Status.choices],
    })


@pilot_admin_required
@require_POST
def request_manual_link(request, pk: int):
    req = get_object_or_404(CareRequest, pk=pk)
    _guard(request, lambda: care_services.set_manual_meeting_link(req, request.user, request.POST.get("url", "")), _("הקישור נשמר."))
    return redirect("care:request_detail", pk=pk)


@pilot_admin_required
def concerns(request):
    show = request.GET.get("show", "open")
    items = ConcernReport.objects.select_related("reporter", "about_user", "request")
    if show == "open":
        items = items.exclude(status=ConcernReport.Status.CLOSED)
    return render(request, "ops/concerns.html", {"items": items[:200], "show": show})


@pilot_admin_required
def concern_detail(request, pk: int):
    concern = get_object_or_404(ConcernReport.objects.select_related("reporter", "about_user", "request"), pk=pk)
    if request.method == "POST":
        status, note = request.POST.get("status", ""), request.POST.get("note", "")
        _guard(request, lambda: pilot_services.update_concern(request.user, concern, status=status, note=note), _("הדיווח עודכן."))
        return redirect("ops:concern_detail", pk=pk)
    thread = None
    if concern.request_id and request.GET.get("thread") == "1":
        # Reading participants' messages is allowed only for a reported request, and every view is logged.
        thread = list(concern.request.messages.select_related("sender"))
        audit(request.user, "concern.thread_viewed", concern, request_id=concern.request_id)
    about_profile = getattr(concern.about_user, "caregiver_profile", None) if concern.about_user else None
    return render(request, "ops/concern_detail.html", {"concern": concern, "thread": thread, "statuses": ConcernReport.Status.choices, "about_profile": about_profile})


@pilot_admin_required
def audit_log(request):
    action = request.GET.get("action", "").strip()
    events = AuditEvent.objects.select_related("actor")
    if action:
        events = events.filter(action__startswith=action)
    return render(request, "ops/audit.html", {"events": events[:300], "action": action})


@pilot_admin_required
@require_POST
def export_requests(request):
    """Minimal operational export: statuses and timestamps only. No names, contact details or free text."""
    audit(request.user, "export.requests", rows=CareRequest.objects.count())
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="pilot-requests.csv"'
    response["Cache-Control"] = "no-store"
    writer = csv.writer(response)
    writer.writerow(["request_id", "group_id", "status", "mode", "is_demo", "children_count", "created_at", "sent_at", "responded_at", "closed_at"])
    for r in CareRequest.objects.order_by("pk").iterator():
        stamps = [d.isoformat() if d else "" for d in (r.created_at, r.sent_at, r.responded_at, r.closed_at)]
        writer.writerow([r.pk, r.group_id, r.status, r.mode, r.is_demo, r.children_count, *stamps])
    return response
