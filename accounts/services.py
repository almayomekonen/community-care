"""Account rules: sign-up, e-mail verification, caregiver verification workflow, suspension, deletion."""

from __future__ import annotations

import secrets
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext as _

from integrations.notifications import notify
from pilot.services import PilotError, audit

from .models import (
    CaregiverProfile,
    EmailVerificationCode,
    ParentProfile,
    User,
    VerificationReview,
    VerificationStatus,
)

CODE_TTL = timedelta(minutes=15)
MAX_CODE_ATTEMPTS = 5
SELF_SIGNUP_ROLES = (User.Role.PARENT, User.Role.CAREGIVER)


def _hash_code(user_id: int, code: str) -> str:
    return salted_hmac("email-verification", f"{user_id}:{code}").hexdigest()


def create_account(*, email: str, password: str, first_name: str, last_name: str, role: str, phone: str = "") -> User:
    if role not in SELF_SIGNUP_ROLES:
        raise PilotError(_("לא ניתן להירשם בתפקיד זה."))
    with transaction.atomic():
        user = User.objects.create_user(
            email=email, password=password, first_name=first_name.strip(), last_name=last_name.strip(), role=role, phone=phone.strip()
        )
        if role == User.Role.PARENT:
            ParentProfile.objects.create(user=user)
        else:
            CaregiverProfile.objects.create(user=user)
        audit(user, "account.created", user, role=role)
    send_email_code(user)
    return user


def send_email_code(user: User) -> None:
    code = f"{secrets.randbelow(10**6):06d}"
    EmailVerificationCode.objects.filter(user=user, used_at__isnull=True).delete()
    EmailVerificationCode.objects.create(user=user, code_hash=_hash_code(user.pk, code), expires_at=timezone.now() + CODE_TTL)
    notify(user, _("קוד אימות לפיילוט"), _("קוד האימות שלך: %(code)s (תקף ל-15 דקות)") % {"code": code})


def verify_email_code(user: User, code: str) -> bool:
    record = EmailVerificationCode.objects.filter(user=user, used_at__isnull=True).order_by("-created_at").first()
    if record is None or record.expires_at <= timezone.now() or record.attempts >= MAX_CODE_ATTEMPTS:
        return False
    if not constant_time_compare(record.code_hash, _hash_code(user.pk, code.strip())):
        record.attempts += 1
        record.save(update_fields=["attempts"])
        return False
    now = timezone.now()
    record.used_at = now
    record.save(update_fields=["used_at"])
    user.email_verified_at = now
    user.save(update_fields=["email_verified_at"])
    audit(user, "account.email_verified", user)
    return True


# --- caregiver verification workflow -------------------------------------------
S = VerificationStatus
ADMIN_TRANSITIONS: dict[str, set[str]] = {
    S.NOT_STARTED: set(),
    S.SUBMITTED: {S.NEEDS_REVIEW, S.APPROVED, S.REJECTED},
    S.NEEDS_REVIEW: {S.APPROVED, S.REJECTED},
    S.APPROVED: {S.SUSPENDED, S.NEEDS_REVIEW},
    S.REJECTED: {S.NEEDS_REVIEW},
    S.SUSPENDED: {S.APPROVED, S.NEEDS_REVIEW, S.REJECTED},
}
CAREGIVER_SUBMIT_FROM = {S.NOT_STARTED, S.NEEDS_REVIEW}


def _record_review(profile: CaregiverProfile, to_status: str, actor: User, note: str, checks: list[str] | None = None) -> None:
    previous = profile.verification_status
    profile.verification_status = to_status
    profile.save(update_fields=["verification_status", "updated_at"])
    VerificationReview.objects.create(caregiver=profile, from_status=previous, to_status=to_status, actor=actor, note=note[:500], checks=checks or [])
    audit(actor, "verification.status_changed", profile, previous=previous, new=to_status, checks=checks or [])


def submit_for_review(profile: CaregiverProfile, actor: User) -> None:
    if actor.pk != profile.user_id:
        raise PilotError(_("אין הרשאה."))
    with transaction.atomic():
        profile = CaregiverProfile.objects.select_for_update().get(pk=profile.pk)
        if profile.verification_status not in CAREGIVER_SUBMIT_FROM:
            raise PilotError(_("לא ניתן להגיש בשלב זה."))
        if not profile.area_id or not profile.experience_summary.strip():
            raise PilotError(_("יש להשלים אזור שירות ותיאור ניסיון לפני ההגשה."))
        _record_review(profile, S.SUBMITTED, actor, "")


def set_verification_status(profile: CaregiverProfile, to_status: str, actor: User, note: str = "", checks=(), fingerprint: str | None = None) -> None:
    """Only a pilot administrator may decide. Leaving 'approved' closes the caregiver's open requests.

    Approval must record which review steps were actually carried out (at least one); that record
    is what parents are shown. An approval can never claim a step that was not ticked.
    """
    from care.services import cancel_open_requests_for

    if not actor.is_pilot_admin:
        raise PilotError(_("רק מנהל/ת פיילוט רשאי/ת לשנות סטטוס אימות."))
    checks = [key for key in settings.PILOT_REVIEW_STEPS if key in set(checks)]
    if to_status == S.APPROVED and not checks:
        raise PilotError(_("כדי לאשר יש לסמן לפחות שלב בדיקה אחד שבוצע בפועל."))
    if to_status != S.APPROVED:
        checks = []
    with transaction.atomic():
        # Decide on the row as it is NOW (locked), not as it was when the page was loaded.
        current = CaregiverProfile.objects.select_for_update().select_related("user", "area").get(pk=profile.pk)
        if to_status not in ADMIN_TRANSITIONS.get(current.verification_status, set()):
            raise PilotError(_("מעבר סטטוס לא חוקי."))
        if to_status == S.APPROVED and fingerprint is not None and not constant_time_compare(fingerprint, review_fingerprint(current)):
            raise PilotError(_("הפרופיל השתנה מאז שנטען. רעננו את העמוד ובדקו שוב לפני אישור."))
        was_approved = current.is_approved
        _record_review(current, to_status, actor, note, checks)
        profile.verification_status = current.verification_status
        if was_approved and to_status != S.APPROVED:
            cancel_open_requests_for(profile.user, actor=actor, note="caregiver no longer approved")
    notify(profile.user, _("עדכון סטטוס בפיילוט"), _("סטטוס האימות שלך התעדכן. היכנסו לאתר לפרטים."))


# --- re-review after profile edits (security review V-02) -------------------------
#: Caregiver fields a parent sees or that the pilot review was about. Changing any of them on an
#: approved profile revokes the approval until a pilot administrator reviews again.
REVIEW_FIELDS = {
    "first_name": "שם פרטי",
    "last_name": "שם משפחה",
    "area": "אזור שירות",
    "experience_years": "שנות ניסיון",
    "experience_summary": "תיאור ניסיון",
}


def review_field_values(profile: CaregiverProfile) -> dict[str, str]:
    """Current values of the review-relevant fields, normalised so that no-op saves compare equal."""
    user = profile.user
    return {
        "first_name": " ".join(user.first_name.split()),
        "last_name": " ".join(user.last_name.split()),
        "area": str(profile.area) if profile.area_id else "",
        "experience_years": str(profile.experience_years),
        "experience_summary": " ".join(profile.experience_summary.split()),
    }


def review_fingerprint(profile: CaregiverProfile) -> str:
    """Short digest of the review-relevant values, so an approval can be tied to what the reviewer saw."""
    values = review_field_values(profile)
    return salted_hmac("review-fingerprint", "\x1f".join(values[key] for key in REVIEW_FIELDS)).hexdigest()[:32]


def handle_caregiver_profile_edit(profile: CaregiverProfile, before: dict[str, str], actor: User) -> tuple[list[str], bool]:
    """Call after saving a caregiver's own profile edit, with the values from before the save.

    Returns (changed review-relevant fields, whether an approval was revoked). The current status
    is read from the database under a row lock, never from the in-memory copy. If the profile was approved, the approval is
    revoked: status goes back to "submitted", the caregiver drops out of parent matches and any
    open request with them is cancelled. Old and new values go to the admin-only review history;
    the audit log records only which fields changed.
    """
    from care.services import cancel_open_requests_for

    after = review_field_values(profile)
    changed = [key for key in REVIEW_FIELDS if before.get(key) != after[key]]
    if not changed:
        return [], False
    with transaction.atomic():
        status = CaregiverProfile.objects.select_for_update().values_list("verification_status", flat=True).get(pk=profile.pk)
    profile.verification_status = status  # keep the in-memory copy honest
    detail = "; ".join(f"{REVIEW_FIELDS[key]}: «{before.get(key, '')[:60]}» → «{after[key][:60]}»" for key in changed)
    note = (_("הפרופיל נערך על ידי המסייע/ת.") + " " + detail)[:500]
    with transaction.atomic():
        if status == S.APPROVED:
            _record_review(profile, S.SUBMITTED, actor, note)
            cancel_open_requests_for(profile.user, actor=actor, note="caregiver profile edited; approval revoked pending re-review")
        elif status in (S.SUBMITTED, S.NEEDS_REVIEW):
            # Not approved yet, but the reviewer must see that the profile changed under review.
            VerificationReview.objects.create(caregiver=profile, from_status=status, to_status=status, actor=actor, note=note)
        audit(actor, "caregiver.profile_edited", profile, fields=changed, approval_revoked=status == S.APPROVED, status_before=status)
    return changed, status == S.APPROVED


def review_summary(profile: CaregiverProfile) -> dict:
    """What a parent may be told about the pilot review: submitted -> reviewed -> approved.

    Built only from recorded facts. Steps that were not ticked are reported as not done.
    """
    reviews = list(profile.reviews.all())  # newest first
    approval = next((r for r in reviews if r.to_status == S.APPROVED), None) if profile.is_approved else None
    submitted = next((r for r in reviews if r.to_status == S.SUBMITTED), None)
    done = set(approval.checks) if approval else set()
    return {
        "is_approved": profile.is_approved,
        "submitted_at": submitted.created_at if submitted else None,
        "reviewed_at": approval.created_at if approval and done else None,
        "approved_at": approval.created_at if approval else None,
        "steps": [{"key": key, "label": label, "done": key in done} for key, label in settings.PILOT_REVIEW_STEPS.items()],
        "has_record": bool(done),
        "documents_submitted": profile.documents.count(),
        "not_checked": list(settings.PILOT_NOT_CHECKED),
    }


# --- suspension & deletion ------------------------------------------------------
def set_suspended(target: User, suspended: bool, actor: User, reason: str = "") -> None:
    from care.services import cancel_open_requests_for

    if not actor.is_pilot_admin:
        raise PilotError(_("אין הרשאה."))
    if target.pk == actor.pk:
        raise PilotError(_("לא ניתן להשעות את החשבון שלך."))
    with transaction.atomic():
        target.is_suspended = suspended
        target.suspended_reason = reason[:250] if suspended else ""
        target.save(update_fields=["is_suspended", "suspended_reason"])
        audit(actor, "account.suspended" if suspended else "account.unsuspended", target)
        if suspended:
            cancel_open_requests_for(target, actor=actor, note="account suspended")


def delete_account(user: User) -> None:
    """Self-service erasure for the pilot: personal data is removed, anonymous history rows remain."""
    from care.models import AvailabilityWindow, CareRequest, RequestMessage
    from care.services import cancel_open_requests_for

    with transaction.atomic():
        cancel_open_requests_for(user, actor=user, note="account deleted")
        CareRequest.objects.filter(parent=user, status=CareRequest.Status.DRAFT).delete()
        CareRequest.objects.filter(parent=user).update(requirements="")
        RequestMessage.objects.filter(sender=user).update(body="")
        AvailabilityWindow.objects.filter(caregiver=user).delete()
        profile = getattr(user, "caregiver_profile", None)
        if profile is not None:
            for document in profile.documents.all():
                document.file.delete(save=False)
            profile.delete()
        ParentProfile.objects.filter(user=user).delete()
        user.memberships.all().delete()
        user.email_codes.all().delete()
        for consent in user.consents.filter(withdrawn_at__isnull=True):
            consent.withdrawn_at = timezone.now()
            consent.save(update_fields=["withdrawn_at"])
        user.email = f"deleted-{user.pk}@deleted.invalid"
        user.first_name = user.last_name = user.phone = ""
        user.is_active = False
        user.set_unusable_password()
        user.save()
        audit(None, "account.deleted", user)
