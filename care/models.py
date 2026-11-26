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
