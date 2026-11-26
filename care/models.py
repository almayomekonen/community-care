"""Availability, care requests (dry-run only), their history, messages and video meetings."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils.translation import gettext_lazy as _


class AvailabilityWindow(models.Model):
    caregiver = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="availability")
    start = models.DateTimeField(_("התחלה"))
    end = models.DateTimeField(_("סיום"))
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["start"]
        constraints = [models.CheckConstraint(condition=Q(end__gt=F("start")), name="availability_end_after_start")]


class AgeBand(models.TextChoices):
    # Labels avoid "0-2" style ranges, which display reversed in right-to-left text.
    UNDER_3 = "0-2", _("לידה עד 2")
    KINDERGARTEN = "3-6", _("3 עד 6")
    SCHOOL = "7-10", _("7 עד 10")


class CareRequest(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", _("טיוטה")
        SENT = "sent", _("ממתינה למסייע/ת")
        ACCEPTED = "accepted", _("המסייע/ת זמין/ה")
        DECLINED = "declined", _("המסייע/ת לא זמין/ה")
        EXPIRED = "expired", _("פג תוקפה")
        CANCELLED = "cancelled", _("בוטלה")
        DRY_RUN_COMPLETED = "dry_run_completed", _("סוכם · שלב ניסיון")

    class Mode(models.TextChoices):
        DRY_RUN = "dry_run", _("שלב ניסיון – ללא העברת ילד/ה בפועל")

    OPEN_STATUSES = (Status.DRAFT, Status.SENT, Status.ACCEPTED)

    parent = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="care_requests")
    group = models.ForeignKey("pilot.PilotGroup", on_delete=models.PROTECT, related_name="care_requests")
    area = models.ForeignKey("pilot.Area", on_delete=models.PROTECT, verbose_name=_("אזור משוער"))
    radius_km = models.PositiveSmallIntegerField(_("מרחק חיפוש (ק״מ)"), default=3)
    # Optional search origin from the parent's device, coarsened to a ~1 km grid BEFORE it is stored.
    # The precise position is never saved. When empty, the centre of `area` is used.
    origin_lat = models.FloatField(null=True, blank=True)
    origin_lng = models.FloatField(null=True, blank=True)
    start = models.DateTimeField(_("התחלה"))
    end = models.DateTimeField(_("סיום"))
    children_count = models.PositiveSmallIntegerField(_("מספר ילדים"), default=1)
    age_bands = models.CharField(_("קבוצות גיל"), max_length=40, blank=True)
    requirements = models.CharField(_("דרישות כלליות"), max_length=300, blank=True)
    # The only mode that exists. A database constraint keeps it that way.
    mode = models.CharField(max_length=10, choices=Mode.choices, default=Mode.DRY_RUN)
    caregiver = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="incoming_requests"
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    responded_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    # Short video introduction, asked for by the parent after the caregiver confirmed availability.
    intro_requested_at = models.DateTimeField(null=True, blank=True)
    intro_time = models.DateTimeField(_("מועד מוצע לשיחה"), null=True, blank=True)
    # Zoom has no idempotency key for creating meetings. Each attempt is recorded here BEFORE calling
    # Zoom, and the reference is put in the meeting topic, so a meeting whose creation was not confirmed
    # (timeout) can be found at Zoom instead of creating a second one. See care.services.create_video_meeting.
    zoom_attempt_ref = models.CharField(max_length=16, blank=True)
    zoom_attempt_state = models.CharField(max_length=12, blank=True)  # "" | "in_progress" | "uncertain"
    zoom_attempt_at = models.DateTimeField(null=True, blank=True)
    is_demo = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(condition=Q(end__gt=F("start")), name="request_end_after_start"),
            models.CheckConstraint(condition=Q(mode="dry_run"), name="request_dry_run_only"),
            models.CheckConstraint(condition=Q(children_count__gte=1, children_count__lte=6), name="request_children_range"),
        ]

    @property
    def is_open(self) -> bool:
        return self.status in self.OPEN_STATUSES

    @property
    def age_band_labels(self) -> list[str]:
        labels = dict(AgeBand.choices)
        return [str(labels[b]) for b in self.age_bands.split(",") if b in labels]


class RequestStatusHistory(models.Model):
    request = models.ForeignKey(CareRequest, on_delete=models.CASCADE, related_name="history")
    from_status = models.CharField(max_length=20, choices=CareRequest.Status.choices, blank=True)
    to_status = models.CharField(max_length=20, choices=CareRequest.Status.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class RequestMessage(models.Model):
    request = models.ForeignKey(CareRequest, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    body = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


def _share_id() -> str:
    import secrets

    return secrets.token_urlsafe(16)


class LocationShare(models.Model):
    """One participant of an accepted request asks the other to share where they are, for a short time.

    The sharer opens a link in any mobile browser (no app), signs in, agrees, and then sends their
    position one tap at a time (the browser asks for permission). Only the LATEST position is kept,
    rounded to about 100 m. It is deleted when sharing stops, expires, or the request closes. This is
    separate from the ~1 km search origin on CareRequest, which is never live and never shown.
    """

    class Status(models.TextChoices):
        PENDING = "pending", _("ממתין להסכמה")
        ACTIVE = "active", _("משותף")
        STOPPED = "stopped", _("הופסק")
        EXPIRED = "expired", _("פג תוקף")

    OPEN_STATUSES = (Status.PENDING, Status.ACTIVE)

    request = models.ForeignKey(CareRequest, on_delete=models.CASCADE, related_name="location_shares")
    public_id = models.CharField(max_length=32, unique=True, default=_share_id)  # in the link; not a credential (sign-in is required)
    sharer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    expires_at = models.DateTimeField()
    consented_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    close_reason = models.CharField(max_length=40, blank=True)
    # Latest position only (no history). Rounded before storage. Cleared when the share closes.
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)
    accuracy_m = models.PositiveIntegerField(null=True, blank=True)
    # Manual fallback when the browser cannot give a position: a neighbourhood instead.
    manual_area = models.ForeignKey("pilot.Area", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    position_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["request", "sharer"], condition=Q(status__in=["pending", "active"]), name="one_open_share_per_sharer"),
            models.CheckConstraint(condition=Q(lat__isnull=True, lng__isnull=True) | Q(lat__isnull=False, lng__isnull=False), name="share_lat_lng_together"),
            models.CheckConstraint(
                condition=Q(status__in=["pending", "active"]) | Q(lat__isnull=True, manual_area__isnull=True), name="share_closed_has_no_position"
            ),
        ]

    @property
    def is_open(self) -> bool:
        return self.status in self.OPEN_STATUSES


class VideoMeeting(models.Model):
    class Source(models.TextChoices):
        MANUAL = "manual", _("קישור שהוזן ידנית")
        ZOOM = "zoom", _("Zoom")

    request = models.OneToOneField(CareRequest, on_delete=models.CASCADE, related_name="video_meeting")
    source = models.CharField(max_length=10, choices=Source.choices)
    join_url = models.URLField(max_length=500)
    scheduled_for = models.DateTimeField(null=True, blank=True)
    external_id = models.CharField(max_length=60, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
