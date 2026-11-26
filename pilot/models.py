"""Pilot scaffolding: groups, invitations, consent, feature flags, kill switch, audit."""

from __future__ import annotations

import secrets

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class Area(models.Model):
    """A named neighbourhood with an approximate centre. Used instead of exact addresses."""

    name = models.CharField(_("שם האזור"), max_length=80)
    city = models.CharField(_("עיר"), max_length=80)
    lat = models.FloatField()
    lng = models.FloatField()
    is_active = models.BooleanField(default=True)
    is_demo = models.BooleanField(default=False)

    class Meta:
        ordering = ["city", "name"]
        constraints = [models.UniqueConstraint(fields=["city", "name"], name="uniq_area")]

    def __str__(self) -> str:
        return f"{self.name}, {self.city}"


class PilotGroup(models.Model):
    name = models.CharField(_("שם הקבוצה"), max_length=120, unique=True)
    description = models.CharField(_("תיאור"), max_length=250, blank=True)
    is_active = models.BooleanField(_("פעילה"), default=True)
    is_demo = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.name


class Membership(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", _("ממתין לאישור מנהל")
        ACTIVE = "active", _("פעיל")
        REMOVED = "removed", _("הוסר")

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships")
    group = models.ForeignKey(PilotGroup, on_delete=models.CASCADE, related_name="memberships")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    is_coordinator = models.BooleanField(default=False)
    invitation = models.ForeignKey("Invitation", null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "group"], name="uniq_membership")]


def _invite_code() -> str:
    return secrets.token_urlsafe(9)


class Invitation(models.Model):
    class Role(models.TextChoices):
        PARENT = "parent", _("הורה")
        CAREGIVER = "caregiver", _("מסייע/ת")

    group = models.ForeignKey(PilotGroup, on_delete=models.CASCADE, related_name="invitations")
    code = models.CharField(max_length=24, unique=True, default=_invite_code)
    role = models.CharField(max_length=12, choices=Role.choices)
    max_uses = models.PositiveIntegerField(default=1)
    use_count = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def is_usable(self) -> bool:
        return (
            self.revoked_at is None
            and self.use_count < self.max_uses
            and self.expires_at > timezone.now()
            and self.group.is_active
        )


class ConsentRecord(models.Model):
    """One row per consent given. Withdrawal stamps the row; history is never edited away."""

    class Scope(models.TextChoices):
        PILOT_PARTICIPATION = "pilot_participation", _("השתתפות בפיילוט בשלב הניסיון (ללא העברת ילדים בפועל)")

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="consents")
    scope = models.CharField(max_length=40, choices=Scope.choices, default=Scope.PILOT_PARTICIPATION)
    version = models.CharField(max_length=20)
    granted_at = models.DateTimeField(default=timezone.now)
    withdrawn_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-granted_at"]


class FeatureFlag(models.Model):
    class Key(models.TextChoices):
        DISCOVERY = "discovery", _("איתור מסייעים")
        DRY_RUN = "dry_run", _("בקשות השגחה")
        MAP = "map", _("תצוגת מפה")
        VIDEO = "video", _("שיחות היכרות בווידאו")
        DOCUMENT_UPLOAD = "document_upload", _("העלאת מסמכי אימות")
        LOCATION_SHARING = "location_sharing", _("שיתוף מיקום זמני בין משתתפי בקשה")

    key = models.CharField(max_length=30, choices=Key.choices, unique=True)
    enabled = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    #: Defaults used until an administrator changes a flag. Document upload stays off
    #: until storing identity documents has had a privacy/legal review. Live location sharing
    #: likewise stays off until the pilot's privacy review approves it.
    DEFAULTS = {"discovery": True, "dry_run": True, "map": True, "video": True, "document_upload": False, "location_sharing": False}


class PilotConfiguration(models.Model):
    """Singleton row (pk=1) holding pilot-wide settings and the emergency kill switch."""

    kill_switch_active = models.BooleanField(default=False)
    kill_switch_reason = models.CharField(max_length=250, blank=True)
    kill_switch_changed_at = models.DateTimeField(null=True, blank=True)
    consent_version = models.CharField(max_length=20, default="pilot-v2")
    request_expiry_minutes = models.PositiveIntegerField(default=120)
    max_radius_km = models.PositiveIntegerField(default=10)
    retention_days = models.PositiveIntegerField(default=180)

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls) -> PilotConfiguration:
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj


class AuditEvent(models.Model):
    """Append-only record of important actions. Metadata must never hold secrets or child data."""

    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=60, db_index=True)
    target_type = models.CharField(max_length=40, blank=True)
    target_id = models.CharField(max_length=40, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Audit events are append-only.")
        super().save(*args, **kwargs)


class ConcernReport(models.Model):
    """A participant tells the pilot team about a problem. Handled by a pilot administrator."""

    class Category(models.TextChoices):
        SAFETY = "safety", _("חשש לבטיחות או להתנהגות לא הולמת")
        IDENTITY = "identity", _("האדם אינו מי שמוצג בפרופיל")
        CONDUCT = "conduct", _("הודעות או התנהגות לא נעימות")
        OTHER = "other", _("משהו אחר")

    class Status(models.TextChoices):
        OPEN = "open", _("פתוח")
        IN_PROGRESS = "in_progress", _("בטיפול")
        CLOSED = "closed", _("נסגר")

    reporter = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="concerns_filed")
    about_user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="concerns_about")
    request = models.ForeignKey("care.CareRequest", null=True, blank=True, on_delete=models.SET_NULL, related_name="concerns")
    category = models.CharField(_("סוג הפנייה"), max_length=12, choices=Category.choices)
    details = models.TextField(_("מה קרה?"), max_length=1000)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN, db_index=True)
    handled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    resolution_note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
