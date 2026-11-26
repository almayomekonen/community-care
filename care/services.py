"""Discovery eligibility and the care-request state machine (dry-run only)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from accounts.models import User, VerificationStatus
from integrations.maps import GeoPoint, haversine_km, snap_to_grid
from integrations.notifications import notify
from integrations.video import ProviderError, get_video_provider, validate_meeting_link
from pilot.models import ConsentRecord, FeatureFlag, Membership, PilotConfiguration
from pilot.services import PilotError, active_group_ids, audit, has_active_consent, kill_switch_active, require_matching_open

from .models import AvailabilityWindow, CareRequest, RequestMessage, RequestStatusHistory, VideoMeeting

Status = CareRequest.Status


# --- discovery -------------------------------------------------------------------
@dataclass
class Candidate:
    user: User
    distance_km: float
    point: GeoPoint  # coarse display point - never a home address
    reasons: list[str] = field(default_factory=list)
    window: AvailabilityWindow | None = None  # the availability the caregiver marked that covers the request

    @property
    def profile(self):
        return self.user.caregiver_profile


def display_point(user: User) -> GeoPoint:
    """Area centre snapped to a ~1 km grid, plus a small fixed offset so markers do not stack.

    The offset is derived from the account number, not from any real location.
    """
    area = user.caregiver_profile.area
    base = snap_to_grid(GeoPoint(area.lat, area.lng))
    return GeoPoint(round(base.lat + ((user.pk * 37) % 7 - 3) * 0.0012, 4), round(base.lng + ((user.pk * 53) % 7 - 3) * 0.0012, 4))


def participant_block_reason(user: User) -> str | None:
    """Why this user may not take part in matching right now (None = allowed)."""
    if not user.is_active or user.is_suspended:
        return _("החשבון אינו פעיל.")
    if not user.email_verified:
        return _("יש לאמת את כתובת הדוא״ל.")
    if not has_active_consent(user):
        return _("נדרשת הסכמה עדכנית להשתתפות בפיילוט.")
    if not active_group_ids(user):
        return _("יש להצטרף לקבוצת פיילוט ולקבל אישור.")
    return None


def eligible_caregivers(group_id: int, start: datetime, end: datetime):
    """Queryset of caregivers who MAY be shown for this group and time window."""
    consent_version = PilotConfiguration.load().consent_version
    return (
        User.objects.filter(
            role=User.Role.CAREGIVER,
            is_active=True,
            is_suspended=False,
            email_verified_at__isnull=False,
            caregiver_profile__verification_status=VerificationStatus.APPROVED,
            caregiver_profile__unavailable_now=False,
            caregiver_profile__area__isnull=False,
        )
        .filter(
            Exists(Membership.objects.filter(user=OuterRef("pk"), group_id=group_id, group__is_active=True, status=Membership.Status.ACTIVE)),
            Exists(ConsentRecord.objects.filter(user=OuterRef("pk"), version=consent_version, withdrawn_at__isnull=True)),
            Exists(AvailabilityWindow.objects.filter(caregiver=OuterRef("pk"), start__lte=start, end__gte=end)),
        )
        .exclude(Exists(CareRequest.objects.filter(caregiver=OuterRef("pk"), status=Status.ACCEPTED, start__lt=end, end__gt=start)))
        .select_related("caregiver_profile__area")
    )


def find_candidates(parent: User, *, group_id: int, origin: GeoPoint, radius_km: float, start: datetime, end: datetime, bbox=None) -> list[Candidate]:
    """Ranked, explainable results. Ranking uses distance only - no personal characteristics."""
    require_matching_open(FeatureFlag.Key.DISCOVERY)
    if not parent.is_parent or participant_block_reason(parent) or group_id not in active_group_ids(parent):
        raise PilotError(_("אין אפשרות לחפש מסייעים בקבוצה זו."))
    radius_km = min(radius_km, PilotConfiguration.load().max_radius_km)
    results: list[Candidate] = []
    for user in eligible_caregivers(group_id, start, end):
        profile = user.caregiver_profile
        distance = haversine_km(origin, GeoPoint(profile.area.lat, profile.area.lng))
        if distance > radius_km or distance > profile.service_radius_km:
            continue
        point = display_point(user)
        if bbox and not (bbox[0] <= point.lat <= bbox[2] and bbox[1] <= point.lng <= bbox[3]):
            continue
        results.append(
            Candidate(
                user=user,
                distance_km=round(distance, 1),
                point=point,
                window=AvailabilityWindow.objects.filter(caregiver=user, start__lte=start, end__gte=end).order_by("start").first(),
                reasons=[
                    _("סימנ/ה זמינות בחלון הזמן שביקשת (טרם אישר/ה)"),
                    _("קרוב מאוד אליך (פחות מק״מ, בקירוב)") if distance < 1 else _("בטווח המרחק שבחרת (כ-%(km)s ק״מ בקו אווירי, בקירוב)") % {"km": round(distance, 1)},
                    _("חבר/ה בקהילה שלך, שאושרה לפיילוט"),
                    _("עבר/ה את תהליך הבדיקה של הפיילוט (לא בדיקת רקע)"),
                ],
            )
        )
    results.sort(key=lambda c: (c.distance_km, c.user.pk))
    return results


def request_origin(req: CareRequest) -> GeoPoint:
    """Where distances are measured from: the parent's coarse device location if they shared one, else the area centre."""
    if req.origin_lat is not None and req.origin_lng is not None:
        return GeoPoint(req.origin_lat, req.origin_lng)
    return GeoPoint(req.area.lat, req.area.lng)


def candidates_for_request(req: CareRequest, bbox=None) -> list[Candidate]:
    return find_candidates(req.parent, group_id=req.group_id, origin=request_origin(req), radius_km=req.radius_km, start=req.start, end=req.end, bbox=bbox)


# --- state machine ---------------------------------------------------------------
TRANSITIONS: dict[str, set[str]] = {
    Status.DRAFT: {Status.SENT, Status.CANCELLED},
    Status.SENT: {Status.ACCEPTED, Status.DECLINED, Status.EXPIRED, Status.CANCELLED},
    Status.ACCEPTED: {Status.CANCELLED, Status.DRY_RUN_COMPLETED},
    Status.DECLINED: set(),
    Status.EXPIRED: set(),
    Status.CANCELLED: set(),
    Status.DRY_RUN_COMPLETED: set(),
}
CLOSED = {Status.DECLINED, Status.EXPIRED, Status.CANCELLED, Status.DRY_RUN_COMPLETED}


def _transition(req: CareRequest, to_status: str, actor: User | None, note: str = "") -> None:
    if to_status not in TRANSITIONS[req.status]:
        raise PilotError(_("הפעולה אינה אפשרית במצב הנוכחי של הבקשה."))
    previous, now = req.status, timezone.now()
    req.status = to_status
    if to_status in CLOSED:
        req.closed_at = now
    req.save()
    RequestStatusHistory.objects.create(request=req, from_status=previous, to_status=to_status, actor=actor, note=note[:200])
    audit(actor, "request.status_changed", req, previous=previous, new=to_status)
    if to_status in CLOSED:
        from .location import close_for_request

        close_for_request(req, "request_" + to_status)  # a closed request never keeps a shared position
        meeting = VideoMeeting.objects.filter(request=req, source=VideoMeeting.Source.ZOOM).exclude(external_id="").first()
        if meeting is not None:
            # After the database change is committed, so a Zoom outage can never block closing a request.
            transaction.on_commit(lambda pk=meeting.pk: delete_zoom_meeting(pk))


def _locked(req: CareRequest) -> CareRequest:
    return CareRequest.objects.select_for_update().get(pk=req.pk)


def create_draft(
    parent: User, *, group, area, radius_km: int, start: datetime, end: datetime, children_count: int, age_bands: str, requirements: str,
    origin: GeoPoint | None = None,
) -> CareRequest:
    require_matching_open(FeatureFlag.Key.DRY_RUN)
    reason = None if parent.is_parent else _("רק הורים יכולים ליצור בקשה.")
    reason = reason or participant_block_reason(parent)
    if reason:
        raise PilotError(reason)
    if group.pk not in active_group_ids(parent):
        raise PilotError(_("אינך חבר/ה פעיל/ה בקבוצה זו."))
    if start <= timezone.now():
        raise PilotError(_("מועד ההתחלה חייב להיות בעתיד."))
    if end <= start or end - start > timedelta(hours=12):
        raise PilotError(_("חלון הזמן חייב להיות בין דקה ל-12 שעות."))
    with transaction.atomic():
        req = CareRequest.objects.create(
            parent=parent, group=group, area=area, radius_km=radius_km, start=start, end=end,
            children_count=children_count, age_bands=age_bands, requirements=requirements, is_demo=parent.is_demo,
            **({"origin_lat": snap_to_grid(origin).lat, "origin_lng": snap_to_grid(origin).lng} if origin else {}),
        )
        RequestStatusHistory.objects.create(request=req, from_status="", to_status=Status.DRAFT, actor=parent)
        audit(parent, "request.created", req)
    return req


def send_request(req: CareRequest, parent: User, caregiver_id: int) -> CareRequest:
    # Defence in depth: this build has no real-handover code path at all.
    assert settings.REAL_HANDOVER_ENABLED is False and req.mode == CareRequest.Mode.DRY_RUN
    require_matching_open(FeatureFlag.Key.DRY_RUN)
    with transaction.atomic():
        req = _locked(req)
        if req.parent_id != parent.pk:
            raise PilotError(_("אין הרשאה."))
        if req.start <= timezone.now():
            raise PilotError(_("חלון הזמן של הבקשה כבר התחיל. צרו בקשה חדשה."))
        live = CareRequest.objects.filter(parent=parent, status__in=[Status.SENT, Status.ACCEPTED], start__lt=req.end, end__gt=req.start).exclude(pk=req.pk)
        if live.exists():
            raise PilotError(_("כבר יש לך בקשה פעילה לאותן שעות. חכו לתשובה או בטלו אותה לפני פנייה למסייע/ת נוסף/ת."))
        match = next((c for c in candidates_for_request(req) if c.user.pk == caregiver_id), None)
        if match is None:
            raise PilotError(_("המסייע/ת כבר לא מופיע/ה כמתאים/ה לבקשה זו. רעננו את התוצאות."))
        now = timezone.now()
        req.caregiver = match.user
        req.sent_at = now
        req.expires_at = min(now + timedelta(minutes=PilotConfiguration.load().request_expiry_minutes), req.start)
        _transition(req, Status.SENT, parent)
    notify(match.user, _("בקשת השגחה חדשה"), _("הורה מהקהילה שלך מחפש/ת השגחה. היכנסו לאתר כדי לענות."))
    return req


def respond(req: CareRequest, caregiver: User, accept: bool) -> CareRequest:
    """The caregiver's explicit answer. Nothing is ever accepted automatically."""
    with transaction.atomic():
        req = _locked(req)
        if req.caregiver_id != caregiver.pk or not caregiver.is_caregiver:
            raise PilotError(_("אין הרשאה."))
        if req.status == Status.SENT and req.expires_at and req.expires_at <= timezone.now():
            _transition(req, Status.EXPIRED, None, "expired before response")
            expired = True
        else:
            expired = False
            if accept:
                require_matching_open(FeatureFlag.Key.DRY_RUN)
                if participant_block_reason(caregiver) or not caregiver.caregiver_profile.is_approved or req.group_id not in active_group_ids(caregiver):
                    raise PilotError(_("אין באפשרותך לאשר בקשות כרגע."))
                if CareRequest.objects.filter(caregiver=caregiver, status=Status.ACCEPTED, start__lt=req.end, end__gt=req.start).exists():
                    raise PilotError(_("כבר אישרת בקשה אחרת באותו חלון זמן."))
            req.responded_at = timezone.now()
            _transition(req, Status.ACCEPTED if accept else Status.DECLINED, caregiver)
    if expired:
        raise PilotError(_("תוקף הבקשה פג לפני שנענתה."))
    notify(req.parent, _("עדכון לבקשת ההשגחה"), _("המסייע/ת ענה/תה לבקשה שלך. היכנסו לאתר לפרטים."))
    return req


def cancel(req: CareRequest, actor: User, note: str = "") -> CareRequest:
    with transaction.atomic():
        req = _locked(req)
        is_parent = req.parent_id == actor.pk
        is_assigned = req.caregiver_id == actor.pk and req.status == Status.ACCEPTED
        if not (is_parent or is_assigned or actor.is_pilot_admin):
            raise PilotError(_("אין הרשאה."))
        _transition(req, Status.CANCELLED, actor, note)
    for other in (req.parent, req.caregiver):
        if other is not None and other.pk != actor.pk and req.sent_at:
            notify(other, _("בקשת ההשגחה בוטלה"), _("בקשת השגחה בפיילוט בוטלה. היכנסו לאתר לפרטים."))
    return req


def complete_dry_run(req: CareRequest, actor: User) -> CareRequest:
    """The parent's decision to go ahead with this caregiver.

    While real handovers are disabled this is where the process ends: the request is recorded as
    agreed in the trial stage and nothing further is arranged by the system.
    """
    assert settings.REAL_HANDOVER_ENABLED is False and req.mode == CareRequest.Mode.DRY_RUN
    require_matching_open(FeatureFlag.Key.DRY_RUN)
    with transaction.atomic():
        req = _locked(req)
        if actor.pk != req.parent_id and not actor.is_pilot_admin:
            raise PilotError(_("רק ההורה מחליט/ה אם להמשיך."))
        _transition(req, Status.DRY_RUN_COMPLETED, actor, "parent decided to proceed (trial stage, no handover)")
    if req.caregiver is not None:
        notify(req.caregiver, _("ההורה החליט/ה להמשיך"), _("ההורה סיכם/ה איתך בשלב הניסיון. היכנסו לאתר לפרטים."))
    return req


def expire_due(now: datetime | None = None) -> int:
    now = now or timezone.now()
    count = 0
    for pk in CareRequest.objects.filter(status=Status.SENT, expires_at__lte=now).values_list("pk", flat=True):
        with transaction.atomic():
            req = CareRequest.objects.select_for_update().get(pk=pk)
            if req.status == Status.SENT:
                _transition(req, Status.EXPIRED, None, "no response in time")
                count += 1
    from .location import expire_due_shares

    expire_due_shares()
    return count


def cancel_open_requests_for(user: User, *, actor: User | None, note: str) -> int:
    """Close everything a user is part of (suspension, consent withdrawal, loss of approval)."""
    from django.db.models import Q

    count = 0
    open_requests = CareRequest.objects.filter(Q(parent=user) | Q(caregiver=user), status__in=[Status.DRAFT, Status.SENT, Status.ACCEPTED])
    for req in open_requests.select_for_update():
        was_sent = req.status in (Status.SENT, Status.ACCEPTED)
        _transition(req, Status.CANCELLED, actor, note)
        count += 1
        other = req.caregiver if req.parent_id == user.pk else req.parent
        if was_sent and other is not None and other.pk != user.pk:
            notify(other, _("בקשת ההשגחה בוטלה"), _("בקשת השגחה שהיית חלק ממנה בוטלה ואינה בתוקף. היכנסו לאתר לפרטים."))
    return count


def cancel_open_requests_in_group(user: User, group_id: int, *, actor: User | None, note: str) -> int:
    """When someone leaves or is removed from a community, close their open requests in that community."""
    from django.db.models import Q

    count = 0
    with transaction.atomic():
        qs = CareRequest.objects.filter(Q(parent=user) | Q(caregiver=user), group_id=group_id, status__in=[Status.DRAFT, Status.SENT, Status.ACCEPTED])
        for req in qs.select_for_update():
            was_sent = req.status in (Status.SENT, Status.ACCEPTED)
            _transition(req, Status.CANCELLED, actor, note)
            count += 1
            other = req.caregiver if req.parent_id == user.pk else req.parent
            if was_sent and other is not None:
                notify(other, _("בקשת ההשגחה בוטלה"), _("בקשת השגחה שהיית חלק ממנה בוטלה ואינה בתוקף. היכנסו לאתר לפרטים."))
    return count


# --- access, messages, video -------------------------------------------------------
def visible_request_or_none(user: User, pk: int) -> CareRequest | None:
    req = CareRequest.objects.select_related("parent", "caregiver", "area", "group").filter(pk=pk).first()
    if req is None:
        return None
    if req.parent_id == user.pk or user.is_pilot_admin:
        return req
    if req.caregiver_id == user.pk and req.status != Status.DRAFT:
        return req
    return None


def post_message(req: CareRequest, sender: User, body: str) -> RequestMessage:
    body = body.strip()
    if sender.pk not in (req.parent_id, req.caregiver_id):
        raise PilotError(_("אין הרשאה."))
    if kill_switch_active():
        raise PilotError(_("הפעילות בפיילוט הושהתה זמנית על ידי צוות הפיילוט."))
    if req.status != Status.ACCEPTED:
        raise PilotError(_("אפשר לשלוח הודעות רק אחרי שהמסייע/ת ענה/תה שהוא/היא זמין/ה."))
    if not body:
        raise PilotError(_("ההודעה ריקה."))
    return RequestMessage.objects.create(request=req, sender=sender, body=body[:500])


def _video_allowed(req: CareRequest) -> None:
    require_matching_open(FeatureFlag.Key.VIDEO)
    if req.status != Status.ACCEPTED:
        raise PilotError(_("שיחת וידאו אפשרית רק לאחר שהמסייע/ת אישר/ה את הבקשה."))
    if hasattr(req, "video_meeting"):
        raise PilotError(_("כבר קיימת שיחת וידאו לבקשה זו."))


def caregiver_for_profile(viewer: User, req: CareRequest, caregiver_id: int) -> User | None:
    """A parent may open a caregiver's profile only in the context of their own request:
    while that caregiver is a current match for the draft, or once the request was sent to them."""
    if req.parent_id != viewer.pk and not viewer.is_pilot_admin:
        return None
    if req.caregiver_id == caregiver_id and req.status in (Status.SENT, Status.ACCEPTED):
        return req.caregiver
    if req.status == Status.DRAFT and req.parent_id == viewer.pk:
        try:
            return next((c.user for c in candidates_for_request(req) if c.user.pk == caregiver_id), None)
        except PilotError:
            return None
    return None


def request_intro(req: CareRequest, parent: User, when: datetime | None = None) -> CareRequest:
    """The parent asks for a short video introduction before deciding.

    With Zoom configured the meeting is created now (this tap is the explicit user action).
    Otherwise the request waits for a pilot administrator to add a meeting link.
    """
    if req.parent_id != parent.pk:
        raise PilotError(_("אין הרשאה."))
    _video_allowed(req)
    if when is not None and not (timezone.now() <= when <= req.start):
        raise PilotError(_("מועד השיחה צריך להיות מעכשיו ועד תחילת ההשגחה המבוקשת."))
    if req.intro_requested_at is None:
        req.intro_requested_at = timezone.now()
        req.intro_time = when
        req.save(update_fields=["intro_requested_at", "intro_time", "updated_at"])
        audit(parent, "intro.requested", req)
        notify(req.caregiver, _("בקשה לשיחת היכרות"), _("ההורה מבקש/ת שיחת וידאו קצרה. היכנסו לאתר לפרטים."))
    if get_video_provider().can_create_automatically:
        try:
            create_video_meeting(req, parent)
        except PilotError:
            # The request for a call stays recorded. The page offers "try again", and a pilot
            # administrator can still add a link by hand. No link is ever made up.
            audit(parent, "intro.zoom_failed", req)
    return req


#: An attempt still marked "in progress" after this long is treated as unconfirmed (its process may have died).
ZOOM_ATTEMPT_STALE = timedelta(minutes=2)
#: After an unconfirmed attempt, wait this long before checking Zoom's meeting list (it may lag a moment).
ZOOM_RECHECK_AFTER = timedelta(seconds=30)
ZOOM_FAILED_MSG = gettext_lazy("לא הצלחנו ליצור שיחת וידאו כרגע. נסו שוב או פנו לצוות הפיילוט.")
ZOOM_UNCONFIRMED_MSG = gettext_lazy(
    "לא קיבלנו מ-Zoom אישור אם השיחה נוצרה. כדי לא ליצור שיחה כפולה נבדוק זאת לפני ניסיון נוסף: "
    "נסו שוב בעוד חצי דקה, או שצוות הפיילוט יוסיף קישור ידנית."
)


def zoom_topic(req: CareRequest) -> str:
    """No names. The reference lets a meeting whose creation was not confirmed be found at Zoom."""
    return f"Pilot introduction #{req.pk} ref {req.zoom_attempt_ref}"


def create_video_meeting(req: CareRequest, actor: User) -> VideoMeeting:
    """Created only by an explicit click of a participant, never automatically.

    Zoom offers no idempotency key for creating meetings, so a timeout can leave a meeting at Zoom
    that we never heard about. To never knowingly create a duplicate:
    1. Claim the attempt in the database first (one at a time per request) and keep a reference that
       goes into the meeting topic.
    2. If an earlier attempt's outcome is unknown, look the reference up in Zoom's meeting list and
       adopt what is found. Only when Zoom's list says it does not exist is a new meeting created.
    3. If the list cannot be read (missing scope, outage), stop and say so; the pilot team can still
       add a link by hand.
    The network calls happen outside any database transaction.
    """
    import secrets

    if actor.pk not in (req.parent_id, req.caregiver_id):
        raise PilotError(_("אין הרשאה."))
    _video_allowed(req)
    provider = get_video_provider()
    if not provider.can_create_automatically:
        raise PilotError(_("יצירת שיחה אוטומטית אינה מוגדרת. צוות הפיילוט יכול להוסיף קישור ידנית."))
    now = timezone.now()
    with transaction.atomic():
        locked = _locked(req)
        _video_allowed(locked)
        state, since = locked.zoom_attempt_state, now - (locked.zoom_attempt_at or now - ZOOM_ATTEMPT_STALE)
        if state == "in_progress" and since < ZOOM_ATTEMPT_STALE:
            raise PilotError(_("יצירת השיחה כבר מתבצעת. רעננו את העמוד בעוד רגע."))
        if state in ("in_progress", "uncertain") and since < ZOOM_RECHECK_AFTER:
            raise PilotError(ZOOM_UNCONFIRMED_MSG)
        must_check = state in ("in_progress", "uncertain")
        locked.zoom_attempt_ref = locked.zoom_attempt_ref or secrets.token_hex(6)
        locked.zoom_attempt_state, locked.zoom_attempt_at = "in_progress", now
        locked.save(update_fields=["zoom_attempt_ref", "zoom_attempt_state", "zoom_attempt_at", "updated_at"])
    req.zoom_attempt_ref = locked.zoom_attempt_ref
    marker = f"ref {locked.zoom_attempt_ref}"

    info, extras, step = None, [], "check"
    try:
        if must_check:
            found = provider.find_meetings(marker)
            if found:
                info, extras = found[0], found[1:]
                audit(actor, "video.zoom_reconciled", req, found=len(found))
        if info is None:
            step = "create"
            info = provider.create_meeting(topic=zoom_topic(req), duration_minutes=settings.INTRO_CALL_MINUTES, start_time=req.intro_time)
    except ProviderError as exc:
        # Unknown outcome: the create may have happened, or we could not check. Never retry blindly.
        unconfirmed = (step == "check") or exc.uncertain
        CareRequest.objects.filter(pk=req.pk).update(zoom_attempt_state="uncertain" if unconfirmed else "", zoom_attempt_at=now)
        audit(actor, "video.zoom_unconfirmed" if unconfirmed else "video.zoom_failed", req, step=step, http_status=exc.status)
        raise PilotError(ZOOM_UNCONFIRMED_MSG if unconfirmed else ZOOM_FAILED_MSG) from None

    meeting, refusal = None, None
    with transaction.atomic():
        locked = _locked(req)
        CareRequest.objects.filter(pk=req.pk).update(zoom_attempt_state="", zoom_attempt_at=None)
        try:
            _video_allowed(locked)  # the request may have closed, or a link been added by hand, meanwhile
        except PilotError as exc:
            refusal = exc
        else:
            meeting = VideoMeeting.objects.create(
                request=locked, source=VideoMeeting.Source.ZOOM, join_url=info.join_url, external_id=info.external_id, created_by=actor, scheduled_for=req.intro_time
            )
            audit(actor, "video.created", req, source="zoom", reconciled=must_check)
    # Meetings at Zoom that will not be used: duplicates found by the check, or all of them if the request
    # can no longer have one. Removed after the commit, best effort.
    for unused in ([info, *extras] if refusal else extras):
        delete_zoom_meeting_at_zoom(req, unused.external_id)
    if refusal:
        raise refusal
    return meeting


def delete_zoom_meeting_at_zoom(req: CareRequest, external_id: str) -> bool:
    """Best effort removal of one meeting at Zoom; the outcome goes to the audit log, never raised."""
    provider = get_video_provider()
    if not external_id or not hasattr(provider, "delete_meeting"):
        audit(None, "video.zoom_delete_skipped", req, reason="zoom_not_configured")
        return False
    try:
        provider.delete_meeting(external_id)
    except ProviderError as exc:
        if exc.status != 404:  # 404: already gone at Zoom, which is the goal
            audit(None, "video.zoom_delete_failed", req, http_status=exc.status)
            return False
    audit(None, "video.zoom_deleted", req)
    return True


def delete_zoom_meeting(meeting_pk: int) -> bool:
    """When a request closes, remove its Zoom meeting so the join link stops working at Zoom too.

    Best effort: needs the optional meeting-delete scope. A failure is recorded in the audit log and
    never raised (the app itself already stops showing the link once the request is closed).
    """
    meeting = VideoMeeting.objects.select_related("request").filter(pk=meeting_pk, source=VideoMeeting.Source.ZOOM).first()
    if meeting is None:
        return False
    return delete_zoom_meeting_at_zoom(meeting.request, meeting.external_id)


def set_manual_meeting_link(req: CareRequest, actor: User, url: str) -> VideoMeeting:
    if not actor.is_pilot_admin:
        raise PilotError(_("רק צוות הפיילוט יכול להוסיף קישור ידני."))
    _video_allowed(req)
    if not get_video_provider().accepts_manual_link:
        raise PilotError(_("שיחות וידאו אינן מופעלות."))
    try:
        clean = validate_meeting_link(url)
    except ProviderError:
        raise PilotError(_("הקישור חייב להיות קישור https לשירות וידאו מאושר.")) from None
    meeting = VideoMeeting.objects.create(request=req, source=VideoMeeting.Source.MANUAL, join_url=clean, created_by=actor, scheduled_for=req.intro_time)
    audit(actor, "video.manual_link_set", req)
    for person in (req.parent, req.caregiver):
        notify(person, _("שיחת ההיכרות מוכנה"), _("נוסף קישור לשיחת הווידאו. היכנסו לאתר כדי להצטרף."))
    return meeting
