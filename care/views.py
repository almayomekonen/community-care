from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.permissions import role_required
from accounts.ratelimit import ratelimit
from accounts.services import review_summary
from integrations.maps import GeoPoint, get_maps_provider, haversine_km
from integrations.video import get_video_provider
from pilot.models import Area, FeatureFlag
from pilot.services import PilotError, flag_enabled, kill_switch_active

from . import location, services
from .forms import AvailabilityForm, CareRequestForm
from .models import AvailabilityWindow, CareRequest, LocationShare, VideoMeeting

Status = CareRequest.Status


def _request_or_404(request, pk: int) -> CareRequest:
    req = services.visible_request_or_none(request.user, pk)
    if req is None:
        raise Http404  # same answer for "missing" and "not yours"
    return req


# --- caregiver: availability -----------------------------------------------------
@role_required("caregiver")
@require_http_methods(["GET", "POST"])
def availability(request):
    form = AvailabilityForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if request.user.availability.filter(end__gt=timezone.now()).count() >= 30:
            messages.error(request, _("ניתן לשמור עד 30 חלונות עתידיים."))
        else:
            window = form.save(commit=False)
            window.caregiver = request.user
            window.save()
            messages.success(request, _("חלון הזמינות נוסף."))
            return redirect("care:availability")
    return render(request, "care/availability.html", {
        "form": form, "windows": request.user.availability.filter(end__gt=timezone.now()), "profile": request.user.caregiver_profile,
    })


@role_required("caregiver")
@require_POST
def availability_delete(request, pk: int):
    get_object_or_404(AvailabilityWindow, pk=pk, caregiver=request.user).delete()
    messages.info(request, _("חלון הזמינות הוסר."))
    return redirect("care:availability")


@role_required("caregiver")
@require_POST
def toggle_unavailable(request):
    profile = request.user.caregiver_profile
    profile.unavailable_now = request.POST.get("unavailable") == "1"
    profile.save(update_fields=["unavailable_now", "updated_at"])
    messages.info(request, _("סומנת כלא זמין/ה. לא תופיע/י באיתור עד שתשנה/י זאת.") if profile.unavailable_now else _("חזרת להיות זמין/ה לפי החלונות שהגדרת."))
    return redirect("care:availability")


# --- lists -------------------------------------------------------------------------
@role_required("parent", "caregiver")
def request_list(request):
    services.expire_due()
    user = request.user
    if user.is_parent:
        requests = CareRequest.objects.filter(parent=user)
    else:
        requests = CareRequest.objects.filter(caregiver=user).exclude(status=Status.DRAFT)
    return render(request, "care/request_list.html", {"requests": requests.select_related("area", "caregiver", "parent")[:50]})


# --- parent: create ------------------------------------------------------------------
@role_required("parent")
@ratelimit("request_create", limit=20, window_seconds=3600)
@require_http_methods(["GET", "POST"])
def request_new(request):
    blocked = services.participant_block_reason(request.user)
    if not blocked and kill_switch_active():
        blocked = _("הפעילות בפיילוט הושהתה זמנית על ידי צוות הפיילוט. אי אפשר ליצור בקשות כרגע.")
    if blocked:
        messages.info(request, blocked)
        return redirect("home")
    form = CareRequestForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            req = services.create_draft(
                request.user, group=data["group"], area=data["area"], radius_km=data["radius_km"], start=data["start"], end=data["end"],
                children_count=data["children_count"], age_bands=",".join(data["age_bands"]), requirements=data["requirements"],
                origin=data.get("origin"),
            )
        except PilotError as exc:
            form.add_error(None, str(exc))
        else:
            return redirect("care:request_detail", pk=req.pk)
    areas = [{"id": a.pk, "lat": a.lat, "lng": a.lng} for a in form.fields["area"].queryset]
    return render(request, "care/request_new.html", {"form": form, "areas": areas})


# --- detail + discovery ----------------------------------------------------------------
def _candidate_payload(candidate) -> dict:
    """Exactly what a parent may learn about a caregiver before acceptance. Nothing else is serialised."""
    profile = candidate.profile
    return {
        "id": candidate.user.pk,
        "name": candidate.user.public_name,
        "area": profile.area.name,
        "distance_km": candidate.distance_km,
        "experience_years": profile.experience_years,
        "lat": candidate.point.lat,
        "lng": candidate.point.lng,
        "reasons": candidate.reasons,
    }


@login_required
def request_detail(request, pk: int):
    services.expire_due()
    req = _request_or_404(request, pk)
    user = request.user
    is_parent = req.parent_id == user.pk
    context = {
        "req": req, "is_parent": is_parent, "is_assigned_caregiver": req.caregiver_id == user.pk,
        "history": req.history.select_related("actor"), "thread": req.messages.select_related("sender"),
        "meeting": getattr(req, "video_meeting", None), "video_provider": get_video_provider(),
        "can_message": req.status == Status.ACCEPTED and user.pk in (req.parent_id, req.caregiver_id) and not kill_switch_active(),
        "intro_min": timezone.localtime().strftime("%Y-%m-%dT%H:%M"), "intro_max": timezone.localtime(req.start).strftime("%Y-%m-%dT%H:%M"),
        **location.page_context(req, user),
    }
    if context.get("share_asked") is not None:
        context["share_link"] = request.build_absolute_uri(reverse("care:location_share", args=[context["share_asked"].public_id]))
    if is_parent and req.status == Status.DRAFT:
        map_on = flag_enabled(FeatureFlag.Key.MAP)
        provider = get_maps_provider()
        try:
            context["candidates"] = services.candidates_for_request(req)
            context["candidates_json"] = [_candidate_payload(c) for c in context["candidates"]]
            context["discovery_error"] = ""
        except PilotError as exc:
            context["candidates"], context["discovery_error"] = [], str(exc)
        context["map_config"] = provider.client_config() if map_on else {"provider": "none"}
        context["map_notice"] = "flag_off" if not map_on else ("not_configured" if provider.name == "none" else "")
        point = services.request_origin(req)
        context["origin"] = {"lat": point.lat, "lng": point.lng, "radius_km": req.radius_km}
    return render(request, "care/request_detail.html", context)


@role_required("parent")
@ratelimit("candidates", limit=120, window_seconds=600, methods=("GET",))
@require_GET
def candidates_json(request, pk: int):
    """Discovery results for the map. Supports ?bbox=south,west,north,east (map bounds search)."""
    req = get_object_or_404(CareRequest, pk=pk, parent=request.user, status=Status.DRAFT)
    bbox = None
    if request.GET.get("bbox"):
        try:
            bbox = [float(v) for v in request.GET["bbox"].split(",")]
            if len(bbox) != 4 or not all(-180 <= v <= 180 for v in bbox):
                raise ValueError
        except ValueError:
            return JsonResponse({"error": "bad_bbox"}, status=400)
    try:
        candidates = services.candidates_for_request(req, bbox=bbox)
    except PilotError as exc:
        return JsonResponse({"error": "unavailable", "message": str(exc), "candidates": []}, status=403)
    return JsonResponse({"candidates": [_candidate_payload(c) for c in candidates]})


@login_required
@ratelimit("request_action", limit=60, window_seconds=3600)
@require_POST
def request_action(request, pk: int):
    req = _request_or_404(request, pk)
    user, action = request.user, request.POST.get("action", "")
    try:
        if action == "send":
            services.send_request(req, user, int(request.POST.get("caregiver", "0") or 0))
            messages.success(request, _("הבקשה נשלחה. נעדכן כאן כשהמסייע/ת יענה/תענה."))
        elif action in ("accept", "decline"):
            services.respond(req, user, accept=action == "accept")
            messages.success(request, _("תשובתך נרשמה."))
        elif action == "cancel":
            services.cancel(req, user)
            messages.info(request, _("הבקשה בוטלה."))
        elif action in ("proceed", "complete"):
            services.complete_dry_run(req, user)
            messages.success(request, _("ההחלטה נרשמה. בשלב הניסיון התהליך מסתיים כאן, ללא העברת ילד/ה בפועל."))
        elif action == "intro_request":
            raw = request.POST.get("when", "").strip()
            when = parse_datetime(raw) if raw else None
            if raw and when is None:
                raise ValueError
            if when is not None and timezone.is_naive(when):
                when = timezone.make_aware(when)
            services.request_intro(req, user, when)
            # Say exactly what happened: a meeting is "ready" only if Zoom confirmed it.
            if VideoMeeting.objects.filter(request=req).exists():
                messages.success(request, _("שיחת ה-Zoom נוצרה והקישור מוכן."))
            elif CareRequest.objects.filter(pk=req.pk, zoom_attempt_state="uncertain").exists():
                messages.warning(request, str(services.ZOOM_UNCONFIRMED_MSG))
            elif get_video_provider().can_create_automatically:
                messages.warning(request, _("הבקשה לשיחה נרשמה, אבל Zoom לא אישר יצירת שיחה. אפשר לנסות שוב, וצוות הפיילוט יכול להוסיף קישור ידנית."))
            else:
                messages.success(request, _("הבקשה לשיחת היכרות נשלחה. צוות הפיילוט יוסיף קישור."))
        elif action == "message":
            services.post_message(req, user, request.POST.get("body", ""))
        elif action == "video_create":
            services.create_video_meeting(req, user)
            messages.success(request, _("נוצרה שיחת וידאו."))
        else:
            messages.error(request, _("פעולה לא מוכרת."))
    except (PilotError, ValueError) as exc:
        messages.error(request, str(exc) if isinstance(exc, PilotError) else _("בקשה לא תקינה."))
    return redirect("care:request_detail", pk=pk)


@login_required
def caregiver_profile(request, pk: int, caregiver_id: int):
    """What the pilot reviewed about a caregiver - and what it did not. Reachable only through the viewer's own request."""
    req = _request_or_404(request, pk)
    caregiver = services.caregiver_for_profile(request.user, req, caregiver_id)
    if caregiver is None:
        raise Http404
    profile = caregiver.caregiver_profile
    return render(request, "care/caregiver_profile.html", {
        "req": req, "caregiver": caregiver, "profile": profile, "review": review_summary(profile),
        "can_send": req.status == Status.DRAFT and req.parent_id == request.user.pk,
        "distance_km": round(haversine_km(services.request_origin(req), GeoPoint(profile.area.lat, profile.area.lng)), 1) if profile.area else None,
    })


# --- temporary location sharing (rules in care/location.py) ------------------------------
@login_required
@ratelimit("location_invite", limit=20, window_seconds=3600)
@require_POST
def location_invite(request, pk: int):
    req = _request_or_404(request, pk)
    try:
        location.invite(req, request.user)
        messages.success(request, _("נוצר קישור זמני לשיתוף מיקום. המיקום ישותף רק אם הצד השני יפתח אותו, ייכנס לחשבון ויאשר."))
    except PilotError as exc:
        messages.error(request, str(exc))
    return redirect(reverse("care:request_detail", args=[pk]) + "#location")


@login_required
@ratelimit("location_stop", limit=60, window_seconds=3600)
@require_POST
def location_stop(request, public_id: str):
    share = LocationShare.objects.select_related("request").filter(public_id=public_id).first()
    if share is None or request.user.pk not in (share.sharer_id, share.requested_by_id):
        raise Http404
    location.stop(share, request.user)
    messages.info(request, _("שיתוף המיקום הופסק והמיקום נמחק."))
    return redirect(reverse("care:request_detail", args=[share.request_id]) + "#location")


@login_required
@ratelimit("location_share", limit=60, window_seconds=600)
@require_http_methods(["GET", "POST"])
def location_share(request, public_id: str):
    """The page behind the link. Opens in any mobile browser; only the invited, signed-in person sees it."""
    share = location.share_for_sharer(request.user, public_id)
    if share is None:
        raise Http404  # same answer for "no such link" and "not your link"
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "stop":
                location.stop(share, request.user)
                messages.info(request, _("שיתוף המיקום הופסק והמיקום נמחק."))
            elif action in ("position", "area"):
                if share.status == LocationShare.Status.PENDING:
                    if request.POST.get("agree") != "on":
                        raise PilotError(_("יש לסמן את תיבת ההסכמה לפני השיתוף."))
                    share = location.give_consent(share, request.user)
                if action == "position":
                    location.record_position(share, request.user, request.POST.get("lat"), request.POST.get("lng"), request.POST.get("accuracy"))
                else:
                    location.record_manual_area(share, request.user, request.POST.get("area", ""))
                messages.success(request, _("המיקום עודכן. הוא יישלח שוב רק כשתלחצו שוב."))
            else:
                messages.error(request, _("פעולה לא מוכרת."))
        except PilotError as exc:
            messages.error(request, str(exc))
        return redirect("care:location_share", public_id=public_id)
    share.refresh_from_db()
    return render(request, "care/location_share.html", {
        "share": share, "req": share.request, "asker": share.requested_by, "areas": Area.objects.filter(is_active=True),
        "can_share": share.is_open and location.sharing_available(share.request), "decimals": location.share_decimals(),
        "precision_m": location.PRECISION_METRES[location.share_decimals()],
    })


@login_required
@require_http_methods(["GET", "POST"])
def video_join(request, pk: int):
    """Privacy notice shown before leaving for the video service. Only the two participants may join."""
    req = _request_or_404(request, pk)
    meeting = getattr(req, "video_meeting", None)
    allowed = request.user.pk in (req.parent_id, req.caregiver_id) and req.status == Status.ACCEPTED
    if meeting is None or not allowed or kill_switch_active() or not flag_enabled(FeatureFlag.Key.VIDEO):
        raise Http404
    if request.method == "POST" and request.POST.get("agree") == "on":
        return redirect(meeting.join_url)
    return render(request, "care/video_join.html", {"req": req})
