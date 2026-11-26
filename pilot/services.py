"""Pilot-wide rules: flags, kill switch, consent, membership, audit."""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import AuditEvent, ConsentRecord, FeatureFlag, Invitation, Membership, PilotConfiguration, PilotGroup


class PilotError(Exception):
    """A rule of the pilot blocked the action. The message is safe to show to the user."""


def audit(actor, action: str, target=None, **metadata) -> AuditEvent:
    return AuditEvent.objects.create(
        actor=actor if getattr(actor, "pk", None) else None,
        action=action,
        target_type=target.__class__.__name__ if target is not None else "",
        target_id=str(target.pk) if target is not None else "",
        metadata=metadata,
    )


# --- feature flags & kill switch --------------------------------------------
def flag_enabled(key: str) -> bool:
    flag = FeatureFlag.objects.filter(key=key).first()
    return flag.enabled if flag else FeatureFlag.DEFAULTS.get(key, False)


def all_flags() -> dict[str, bool]:
    stored = dict(FeatureFlag.objects.values_list("key", "enabled"))
    return {key: stored.get(key, FeatureFlag.DEFAULTS[key]) for key in FeatureFlag.Key.values}


def set_flag(actor, key: str, enabled: bool) -> None:
    if key not in FeatureFlag.Key.values:
        raise PilotError(_("דגל לא מוכר."))
    FeatureFlag.objects.update_or_create(key=key, defaults={"enabled": enabled})
    audit(actor, "flag.set", key=key, enabled=enabled)


def kill_switch_active() -> bool:
    return PilotConfiguration.load().kill_switch_active


def set_kill_switch(actor, active: bool, reason: str = "") -> None:
    config = PilotConfiguration.load()
    config.kill_switch_active = active
    config.kill_switch_reason = reason[:250] if active else ""
    config.kill_switch_changed_at = timezone.now()
    config.save(update_fields=["kill_switch_active", "kill_switch_reason", "kill_switch_changed_at"])
    audit(actor, "kill_switch.on" if active else "kill_switch.off", reason=reason[:250])


def matching_open(flag: str = FeatureFlag.Key.DISCOVERY) -> bool:
    """True when the kill switch is off and the given flag is on."""
    return not kill_switch_active() and flag_enabled(flag)


def require_matching_open(flag: str = FeatureFlag.Key.DISCOVERY) -> None:
    if kill_switch_active():
        raise PilotError(_("הפעילות בפיילוט הושהתה זמנית על ידי צוות הפיילוט. נסו שוב מאוחר יותר."))
    if not flag_enabled(flag):
        raise PilotError(_("האפשרות הזו אינה פעילה כרגע בפיילוט."))


# --- consent -----------------------------------------------------------------
def active_consent(user) -> ConsentRecord | None:
    version = PilotConfiguration.load().consent_version
    return ConsentRecord.objects.filter(user=user, version=version, withdrawn_at__isnull=True).first()


def has_active_consent(user) -> bool:
    return active_consent(user) is not None


def grant_consent(user) -> ConsentRecord:
    existing = active_consent(user)
    if existing:
        return existing
    record = ConsentRecord.objects.create(user=user, version=PilotConfiguration.load().consent_version)
    audit(user, "consent.granted", record, version=record.version, scope=record.scope)
    return record


def withdraw_consent(user) -> None:
    """Withdraw participation. Open requests are cancelled by the care app's signal-free call."""
    from care.services import cancel_open_requests_for

    with transaction.atomic():
        now = timezone.now()
        for record in ConsentRecord.objects.filter(user=user, withdrawn_at__isnull=True):
            record.withdrawn_at = now
            record.save(update_fields=["withdrawn_at"])
            audit(user, "consent.withdrawn", record, version=record.version)
        cancel_open_requests_for(user, actor=user, note="consent withdrawn")


# --- groups & invitations ------------------------------------------------------
def active_group_ids(user) -> set[int]:
    return set(
        Membership.objects.filter(user=user, status=Membership.Status.ACTIVE, group__is_active=True).values_list(
            "group_id", flat=True
        )
    )


def create_invitation(actor, group: PilotGroup, role: str, max_uses: int = 1, days_valid: int = 14) -> Invitation:
    if role not in Invitation.Role.values:
        raise PilotError(_("תפקיד לא תקין להזמנה."))
    invitation = Invitation.objects.create(
        group=group,
        role=role,
        max_uses=max(1, min(max_uses, 50)),
        expires_at=timezone.now() + timedelta(days=max(1, min(days_valid, 60))),
        created_by=actor,
    )
    audit(actor, "invitation.created", invitation, group=group.pk, role=role, max_uses=invitation.max_uses)
    return invitation


def redeem_invitation(user, code: str) -> Membership:
    with transaction.atomic():
        invitation = Invitation.objects.select_for_update().select_related("group").filter(code=code.strip()).first()
        # One generic message so codes cannot be probed for "exists but expired".
        if invitation is None or not invitation.is_usable or invitation.role != user.role:
            raise PilotError(_("קוד ההזמנה אינו תקין, פג תוקפו, או שאינו מתאים לסוג החשבון שלך."))
        membership, created = Membership.objects.get_or_create(
            user=user, group=invitation.group, defaults={"status": Membership.Status.ACTIVE, "invitation": invitation}
        )
        if not created:
            if membership.status == Membership.Status.ACTIVE:
                return membership
            if membership.status == Membership.Status.REMOVED:
                raise PilotError(_("לא ניתן להצטרף שוב לקבוצה זו. פנו לצוות הפיילוט."))
            membership.status = Membership.Status.ACTIVE
            membership.invitation = invitation
            membership.save(update_fields=["status", "invitation"])
        Invitation.objects.filter(pk=invitation.pk).update(use_count=F("use_count") + 1)
        audit(user, "membership.joined_by_invitation", membership, group=invitation.group_id)
        return membership


def request_membership(user, group: PilotGroup) -> Membership:
    membership, created = Membership.objects.get_or_create(user=user, group=group)
    if created:
        audit(user, "membership.requested", membership, group=group.pk)
    return membership


def set_membership_status(actor, membership: Membership, status: str) -> None:
    if status not in Membership.Status.values:
        raise PilotError(_("סטטוס לא תקין."))
    from care.services import cancel_open_requests_in_group

    previous = membership.status
    membership.status = status
    membership.save(update_fields=["status"])
    audit(actor, "membership.status_changed", membership, previous=previous, new=status, group=membership.group_id)
    if status != Membership.Status.ACTIVE:
        cancel_open_requests_in_group(membership.user, membership.group_id, actor=actor, note="no longer an active member of this community")


def set_group_active(actor, group: PilotGroup, active: bool) -> None:
    """Deactivating a community closes every open request in it."""
    from care.models import CareRequest
    from care.services import cancel

    group.is_active = active
    group.save(update_fields=["is_active"])
    audit(actor, "group.activated" if active else "group.deactivated", group)
    if not active:
        for req in CareRequest.objects.filter(group=group, status__in=CareRequest.OPEN_STATUSES):
            cancel(req, actor, "community deactivated")


# --- concerns ------------------------------------------------------------------------
def file_concern(reporter, *, category: str, details: str, request=None):
    """A participant reports a problem. The other party is not told. Administrators are alerted."""
    from accounts.models import User
    from integrations.notifications import notify

    from .models import ConcernReport

    if category not in ConcernReport.Category.values or not details.strip():
        raise PilotError(_("יש לבחור סוג פנייה ולתאר בקצרה מה קרה."))
    about = None
    if request is not None:
        if reporter.pk not in (request.parent_id, request.caregiver_id):
            raise PilotError(_("אין הרשאה."))
        about = request.caregiver if reporter.pk == request.parent_id else request.parent
    concern = ConcernReport.objects.create(reporter=reporter, about_user=about, request=request, category=category, details=details.strip()[:1000])
    audit(reporter, "concern.filed", concern, category=category, has_request=request is not None)
    for admin in User.objects.filter(role=User.Role.ADMIN, is_staff=True, is_active=True, is_suspended=False):
        notify(admin, _("דיווח חדש בפיילוט"), _("התקבל דיווח על בעיה. היכנסו לאזור הניהול כדי לטפל בו."))
    return concern


def update_concern(actor, concern, *, status: str, note: str = "") -> None:
    from .models import ConcernReport

    if not actor.is_pilot_admin:
        raise PilotError(_("אין הרשאה."))
    if status not in ConcernReport.Status.values:
        raise PilotError(_("סטטוס לא תקין."))
    previous = concern.status
    concern.status, concern.handled_by, concern.resolution_note = status, actor, note.strip()[:500]
    concern.save()
    audit(actor, "concern.updated", concern, previous=previous, new=status)
