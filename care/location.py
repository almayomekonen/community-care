"""Temporary, consent-based location sharing between the two participants of an accepted request.

Rules (all enforced here, on the server):
- Only while the request is ACCEPTED and its time window has not ended, with the "location_sharing"
  flag on and the emergency stop off.
- One participant asks; only the OTHER participant can share, and only by opening the link while
  signed in to their own account, ticking an explicit agreement, and tapping a button (the browser
  then asks for permission). Nothing is collected in the background; each tap sends one position.
- Only the person who asked sees the position. Administrators and everyone else do not.
- Only the latest position is kept, rounded to about 100 m. It is deleted when either person stops
  sharing, when the share expires (LOCATION_SHARE_MINUTES, never past the end of the request), when
  the request closes, or when the flag/emergency stop turns sharing off. Closed share records keep
  only timestamps and are deleted with their request by the retention clean-up.
- A person can never be located by phone number or any other identifier: there is no such lookup.
"""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.models import User
from integrations.maps import GeoPoint, haversine_km
from integrations.notifications import notify
from pilot.models import Area, FeatureFlag
from pilot.services import PilotError, audit, flag_enabled, kill_switch_active, require_matching_open

from .models import CareRequest, LocationShare

S = LocationShare.Status
MAX_ACCURACY_M = 100_000


def sharing_available(req: CareRequest) -> bool:
    return (
        flag_enabled(FeatureFlag.Key.LOCATION_SHARING) and not kill_switch_active()
        and req.status == CareRequest.Status.ACCEPTED and req.end > timezone.now()
    )


def _require_available(req: CareRequest) -> None:
    require_matching_open(FeatureFlag.Key.LOCATION_SHARING)
    if req.status != CareRequest.Status.ACCEPTED or req.end <= timezone.now():
        raise PilotError(_("שיתוף מיקום אפשרי רק בבקשה פעילה שהמסייע/ת אישר/ה, עד סוף חלון הזמן שלה."))


def other_participant(req: CareRequest, user: User) -> User | None:
    if user.pk == req.parent_id:
        return req.caregiver
    if req.caregiver_id is not None and user.pk == req.caregiver_id:
        return req.parent
    return None


#: Approximate size of one rounding step (north-south), for the text shown to people.
PRECISION_METRES = {2: 1100, 3: 110}


def share_decimals() -> int:
    """Decimal places kept. Never finer than 3 (~110 m) or coarser than 2 (~1.1 km), whatever the setting says."""
    try:
        return min(3, max(2, int(settings.LOCATION_SHARE_DECIMALS)))
    except (TypeError, ValueError):
        return 2


def round_position(lat: float, lng: float) -> tuple[float, float]:
    places = share_decimals()
    return round(lat, places), round(lng, places)


def _close(share: LocationShare, status: str, reason: str, actor: User | None = None) -> None:
    """Close a share and delete its position. The audit entry never contains a position."""
    share.status = status
    share.closed_at = timezone.now()
    share.close_reason = reason[:40]
    share.lat = share.lng = share.accuracy_m = share.manual_area = share.position_at = None
    share.save()
    audit(actor, "location.share_closed", share.request, share=share.pk, reason=reason, status=status)


def refresh(share: LocationShare) -> LocationShare:
    """Apply expiry and every condition that ends a share, before anyone reads or writes it."""
    if not share.is_open:
        return share
    req = share.request
    if share.expires_at <= timezone.now():
        _close(share, S.EXPIRED, "expired")
    elif req.status != CareRequest.Status.ACCEPTED or req.end <= timezone.now():
        _close(share, S.EXPIRED, "request_not_active")
    elif kill_switch_active() or not flag_enabled(FeatureFlag.Key.LOCATION_SHARING):
        _close(share, S.STOPPED, "paused_by_pilot")
    return share


def invite(req: CareRequest, requester: User) -> LocationShare:
    """Ask the other participant to share their location for a limited time. Returns the open share."""
    from .services import participant_block_reason

    _require_available(req)
    sharer = other_participant(req, requester)
    if sharer is None:
        raise PilotError(_("אין הרשאה."))
    reason = participant_block_reason(requester)
    if reason:
        raise PilotError(reason)
    with transaction.atomic():
        CareRequest.objects.select_for_update().get(pk=req.pk)  # one invitation at a time per request
        existing = LocationShare.objects.filter(request=req, sharer=sharer, status__in=LocationShare.OPEN_STATUSES).first()
        if existing is not None and refresh(existing).is_open:
            if existing.requested_by_id != requester.pk:
                raise PilotError(_("כבר קיימת בקשת שיתוף מיקום פתוחה."))
            return existing
        now = timezone.now()
        share = LocationShare.objects.create(
            request=req, sharer=sharer, requested_by=requester, expires_at=min(now + timedelta(minutes=settings.LOCATION_SHARE_MINUTES), req.end)
        )
        audit(requester, "location.share_requested", req, share=share.pk)
    notify(sharer, _("בקשה לשיתוף מיקום"), _("משתתף/ת בבקשת השגחה ביקש/ה שתשתפו מיקום משוער לזמן קצר. זה קורה רק אם תאשרו. היכנסו לאתר לפרטים."))
    return share


def share_for_sharer(user: User, public_id: str) -> LocationShare | None:
    """The share behind a link, only for the person it asks (everyone else gets 'not found')."""
    share = LocationShare.objects.select_related("request", "requested_by").filter(public_id=public_id, sharer=user).first()
    return refresh(share) if share is not None else None


def _writable(share: LocationShare, user: User) -> None:
    from .services import participant_block_reason

    if user.pk != share.sharer_id:
        raise PilotError(_("אין הרשאה."))
    refresh(share)
    if not share.is_open:
        raise PilotError(_("שיתוף המיקום הסתיים. אפשר לבקש קישור חדש מתוך הבקשה."))
    _require_available(share.request)
    reason = participant_block_reason(user)
    if reason:
        raise PilotError(reason)


def give_consent(share: LocationShare, user: User) -> LocationShare:
    """The sharer's explicit agreement. Required before any position is accepted."""
    with transaction.atomic():
        share = LocationShare.objects.select_for_update().select_related("request").get(pk=share.pk)
        _writable(share, user)
        if share.status == S.PENDING:
            share.status, share.consented_at = S.ACTIVE, timezone.now()
            share.save(update_fields=["status", "consented_at"])
            audit(user, "location.share_consented", share.request, share=share.pk)
    return share


def record_position(share: LocationShare, user: User, lat: float, lng: float, accuracy_m: float | None) -> LocationShare:
    """Store ONE position the sharer just sent by tapping. Replaces the previous one; no history."""
    try:
        lat, lng = float(lat), float(lng)
        accuracy = None if accuracy_m in (None, "") else float(accuracy_m)
    except (TypeError, ValueError):
        raise PilotError(_("המיקום שהתקבל אינו תקין.")) from None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180) or lat != lat or lng != lng or (accuracy is not None and not 0 <= accuracy <= MAX_ACCURACY_M):
        raise PilotError(_("המיקום שהתקבל אינו תקין."))
    with transaction.atomic():
        share = LocationShare.objects.select_for_update().select_related("request").get(pk=share.pk)
        _writable(share, user)
        if share.status != S.ACTIVE:
            raise PilotError(_("יש לאשר את השיתוף לפני שליחת מיקום."))
        share.lat, share.lng = round_position(lat, lng)
        share.accuracy_m = None if accuracy is None else int(round(accuracy))
        share.manual_area, share.position_at = None, timezone.now()
        share.save(update_fields=["lat", "lng", "accuracy_m", "manual_area", "position_at"])
        audit(user, "location.position_shared", share.request, share=share.pk, kind="device")  # never the position itself
    return share


def record_manual_area(share: LocationShare, user: User, area_id) -> LocationShare:
    """Fallback when the browser cannot (or may not) give a position: a neighbourhood chosen by hand."""
    area = Area.objects.filter(pk=area_id, is_active=True).first() if str(area_id).isdigit() else None
    if area is None:
        raise PilotError(_("בחרו שכונה מהרשימה."))
    with transaction.atomic():
        share = LocationShare.objects.select_for_update().select_related("request").get(pk=share.pk)
        _writable(share, user)
        if share.status != S.ACTIVE:
            raise PilotError(_("יש לאשר את השיתוף לפני שליחת מיקום."))
        share.lat = share.lng = share.accuracy_m = None
        share.manual_area, share.position_at = area, timezone.now()
        share.save(update_fields=["lat", "lng", "accuracy_m", "manual_area", "position_at"])
        audit(user, "location.position_shared", share.request, share=share.pk, kind="manual_area")
    return share


def stop(share: LocationShare, actor: User) -> LocationShare:
    """Either person can stop at any time; the position is deleted immediately."""
    if actor.pk not in (share.sharer_id, share.requested_by_id):
        raise PilotError(_("אין הרשאה."))
    with transaction.atomic():
        share = LocationShare.objects.select_for_update().select_related("request").get(pk=share.pk)
        if share.is_open:
            _close(share, S.STOPPED, "stopped_by_sharer" if actor.pk == share.sharer_id else "stopped_by_requester", actor)
    return share


def close_for_request(req: CareRequest, reason: str) -> int:
    """Called whenever a request closes: every open share ends and its position is deleted."""
    count = 0
    with transaction.atomic():
        for share in LocationShare.objects.select_for_update().filter(request=req, status__in=LocationShare.OPEN_STATUSES):
            _close(share, S.EXPIRED, reason)
            count += 1
    return count


def expire_due_shares() -> int:
    """Run with the request expiry job: closes shares that timed out or may no longer run."""
    count = 0
    now = timezone.now()
    paused = kill_switch_active() or not flag_enabled(FeatureFlag.Key.LOCATION_SHARING)
    candidates = LocationShare.objects.filter(status__in=LocationShare.OPEN_STATUSES)
    if not paused:
        candidates = candidates.filter(expires_at__lte=now) | candidates.exclude(request__status=CareRequest.Status.ACCEPTED) | candidates.filter(request__end__lte=now)
    for pk in candidates.values_list("pk", flat=True).distinct():
        with transaction.atomic():
            share = LocationShare.objects.select_for_update().select_related("request").get(pk=pk)
            was_open = share.is_open
            if was_open and not refresh(share).is_open:
                count += 1
    return count


def view_for_requester(share: LocationShare, viewer: User) -> dict | None:
    """What the person who asked may see. Rounded position or a neighbourhood; nothing for anyone else."""
    if viewer.pk != share.requested_by_id:
        return None
    refresh(share)
    if not share.is_open:
        return None
    view = {"status": share.status, "expires_at": share.expires_at, "position_at": share.position_at, "manual_area": share.manual_area,
            "has_point": share.lat is not None}
    if share.lat is not None:
        here = GeoPoint(share.lat, share.lng)
        view.update(lat=share.lat, lng=share.lng, accuracy_m=share.accuracy_m,
                    km_from_area=round(haversine_km(here, GeoPoint(share.request.area.lat, share.request.area.lng)), 1))
    if share.position_at:
        view["stale"] = timezone.now() - share.position_at > timedelta(minutes=15)
    return view


def page_context(req: CareRequest, user: User) -> dict:
    """Location section of the request page, for the two participants only."""
    if user.pk not in (req.parent_id, req.caregiver_id):
        return {"location_available": False}
    asked = LocationShare.objects.filter(request=req, requested_by=user, status__in=LocationShare.OPEN_STATUSES).select_related("request__area", "manual_area").first()
    asking_me = LocationShare.objects.filter(request=req, sharer=user, status__in=LocationShare.OPEN_STATUSES).first()
    asked = asked if asked is None or refresh(asked).is_open else None
    asking_me = asking_me if asking_me is None or refresh(asking_me).is_open else None
    return {
        "location_available": sharing_available(req),
        "share_asked": asked,
        "share_asked_view": view_for_requester(asked, user) if asked else None,
        "share_asking_me": asking_me,
    }
