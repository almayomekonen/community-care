"""Users, profiles and the caregiver verification workflow."""

from __future__ import annotations

import os
import uuid

from django.conf import settings
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create(self, email: str, password: str | None, **extra):
        if not email:
            raise ValueError("Email is required")
        user = self.model(email=self.normalize_email(email).lower(), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email: str, password: str | None = None, **extra):
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create(email, password, **extra)

    def create_superuser(self, email: str, password: str | None = None, **extra):
        extra.update(is_staff=True, is_superuser=True, role=User.Role.ADMIN)
        extra.setdefault("email_verified_at", timezone.now())
        return self._create(email, password, **extra)


class User(AbstractUser):
    class Role(models.TextChoices):
        PARENT = "parent", _("הורה / אפוטרופוס")
        CAREGIVER = "caregiver", _("מסייע/ת")
        COORDINATOR = "coordinator", _("רכז/ת קהילה")
        ADMIN = "admin", _("מנהל/ת פיילוט")

    username = None
    email = models.EmailField(_("דוא״ל"), unique=True)
    phone = models.CharField(_("טלפון"), max_length=20, blank=True)
    role = models.CharField(max_length=12, choices=Role.choices)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    is_suspended = models.BooleanField(default=False)
    suspended_reason = models.CharField(max_length=250, blank=True)
    is_demo = models.BooleanField(default=False)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: list[str] = []
    objects = UserManager()

    def __str__(self) -> str:
        return f"User#{self.pk}"  # never the e-mail: this string ends up in logs

    @property
    def public_name(self) -> str:
        """First name plus last initial - the most that other participants ever see."""
        initial = f" {self.last_name[:1]}." if self.last_name else ""
        return f"{self.first_name}{initial}".strip() or _("משתתף/ת")

    @property
    def is_parent(self) -> bool:
        return self.role == self.Role.PARENT

    @property
    def is_caregiver(self) -> bool:
        return self.role == self.Role.CAREGIVER

    @property
    def is_pilot_admin(self) -> bool:
        return self.role == self.Role.ADMIN and self.is_staff and self.is_active and not self.is_suspended

    @property
    def is_coordinator(self) -> bool:
        return self.role == self.Role.COORDINATOR

    @property
    def email_verified(self) -> bool:
        return self.email_verified_at is not None


class EmailVerificationCode(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="email_codes")
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class ParentProfile(models.Model):
    """Deliberately tiny. No child records are stored in this pilot build."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="parent_profile")
    area = models.ForeignKey("pilot.Area", null=True, blank=True, on_delete=models.SET_NULL, verbose_name=_("אזור משוער"))
    updated_at = models.DateTimeField(auto_now=True)


class VerificationStatus(models.TextChoices):
    NOT_STARTED = "not_started", _("טרם התחיל")
    SUBMITTED = "submitted", _("הוגש")
    NEEDS_REVIEW = "needs_review", _("נדרשת בדיקה / השלמה")
    APPROVED = "approved", _("אושר/ה להופעה באיתור בפיילוט")
    REJECTED = "rejected", _("נדחה")
    SUSPENDED = "suspended", _("מושעה")


class CaregiverProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="caregiver_profile")
    area = models.ForeignKey("pilot.Area", null=True, blank=True, on_delete=models.SET_NULL, verbose_name=_("אזור שירות משוער"))
    service_radius_km = models.PositiveSmallIntegerField(_("מרחק מרבי (ק״מ)"), default=3)
    experience_summary = models.TextField(_("ניסיון רלוונטי"), max_length=600, blank=True)
    experience_years = models.PositiveSmallIntegerField(_("שנות ניסיון עם ילדים"), default=0)
    verification_status = models.CharField(
        max_length=14, choices=VerificationStatus.choices, default=VerificationStatus.NOT_STARTED, db_index=True
    )
    unavailable_now = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def is_approved(self) -> bool:
        return self.verification_status == VerificationStatus.APPROVED


class VerificationReview(models.Model):
    """History of every verification status change, with who made it."""

    caregiver = models.ForeignKey(CaregiverProfile, on_delete=models.CASCADE, related_name="reviews")
    from_status = models.CharField(max_length=14, choices=VerificationStatus.choices)
    to_status = models.CharField(max_length=14, choices=VerificationStatus.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    note = models.CharField(max_length=500, blank=True)
    #: Keys of settings.PILOT_REVIEW_STEPS that the reviewer recorded as actually done.
    checks = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class PrivateStorage(FileSystemStorage):
    """Files outside MEDIA/static. There is intentionally no public URL for them."""

    @property
    def base_location(self):  # read lazily so the folder can be configured per environment
        return str(settings.PRIVATE_STORAGE_ROOT)

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    def url(self, name):  # pragma: no cover - guard rail
        raise ValueError("Private documents have no public URL.")


def _document_path(instance, filename: str) -> str:
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
    return f"verification/{instance.caregiver_id}/{uuid.uuid4().hex}.{extension}"


class VerificationDocument(models.Model):
    class Kind(models.TextChoices):
        IDENTITY = "identity", _("מסמך מזהה")
        REFERENCE = "reference", _("המלצה")
        OTHER = "other", _("אחר")

    caregiver = models.ForeignKey(CaregiverProfile, on_delete=models.CASCADE, related_name="documents")
    kind = models.CharField(_("סוג המסמך"), max_length=12, choices=Kind.choices)
    file = models.FileField(_("קובץ"), upload_to=_document_path, storage=PrivateStorage)
    uploaded_at = models.DateTimeField(auto_now_add=True)
