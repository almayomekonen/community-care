"""Shared helpers. Every test uses synthetic people only."""

from __future__ import annotations

import shutil
import tempfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import CaregiverProfile, ParentProfile, User, VerificationStatus
from care.models import AvailabilityWindow
from care.services import create_draft
from pilot.models import Area, ConsentRecord, Membership, PilotConfiguration, PilotGroup

IL = ZoneInfo("Asia/Jerusalem")
PASSWORD = "synthetic-pass-77"
_TMP = tempfile.mkdtemp(prefix="pilot-test-private-")


def tomorrow(hour: int = 8, days: int = 1) -> datetime:
    return (timezone.localtime() + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)


@override_settings(
    RATELIMIT_ENABLED=False, PRIVATE_STORAGE_ROOT=_TMP, MAPS_PROVIDER="none", VIDEO_PROVIDER="manual", NOTIFICATION_PROVIDER="console",
    GOOGLE_MAPS_BROWSER_KEY="", GOOGLE_MAPS_SERVER_KEY="", ZOOM_ACCOUNT_ID="", ZOOM_CLIENT_ID="", ZOOM_CLIENT_SECRET="", ZOOM_HOST_USER="",
    DEBUG=False, SECURE_SSL_REDIRECT=False, TESTING_NOTIFICATIONS=True, TRUSTED_PROXY_COUNT=0, CLIENT_IP_HEADER="",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],  # fast hashing for tests only
)
class PilotTestCase(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(_TMP, ignore_errors=True)

    def setUp(self):
        from django.core.cache import cache

        from integrations.video import forget_all_tokens

        cache.clear()
        forget_all_tokens()  # Zoom tokens live in process memory, not in the cache
        self.group = PilotGroup.objects.create(name="Test group")
        self.center = Area.objects.create(name="Center", city="Testville", lat=32.07, lng=34.77)
        self.near = Area.objects.create(name="Near", city="Testville", lat=32.08, lng=34.77)  # ~1.1 km north
        self.far = Area.objects.create(name="Far", city="Testville", lat=32.20, lng=34.77)  # ~14 km north
        self.version = PilotConfiguration.load().consent_version
        self._n = 0

    # --- people ---------------------------------------------------------------
    def _user(self, role, **extra):
        self._n += 1
        defaults = {"first_name": f"First{self._n}", "last_name": f"Lastname{self._n}", "phone": f"050-555-00{self._n:02d}", "email_verified_at": timezone.now()}
        defaults.update(extra)
        return User.objects.create_user(email=f"{role}{self._n}@test.invalid", password=PASSWORD, role=role, **defaults)

    def enrol(self, user, group=None, consent=True):
        Membership.objects.create(user=user, group=group or self.group, status=Membership.Status.ACTIVE)
        if consent:
            ConsentRecord.objects.create(user=user, version=self.version)

    def make_parent(self, ready=True, group=None, **extra):
        user = self._user(User.Role.PARENT, **extra)
        ParentProfile.objects.create(user=user, area=self.center)
        if ready:
            self.enrol(user, group)
        return user

    def make_caregiver(self, *, status=VerificationStatus.APPROVED, area=None, radius=5, available=True, ready=True, group=None, **extra):
        user = self._user(User.Role.CAREGIVER, **extra)
        CaregiverProfile.objects.create(
            user=user, area=area or self.center, service_radius_km=radius, experience_summary="synthetic", verification_status=status
        )
        if ready:
            self.enrol(user, group)
        if available:
            AvailabilityWindow.objects.create(caregiver=user, start=tomorrow(6), end=tomorrow(20))
        return user

    def make_admin(self):
        return self._user(User.Role.ADMIN, is_staff=True)

    def make_coordinator(self, group=None):
        user = self._user(User.Role.COORDINATOR)
        Membership.objects.create(user=user, group=group or self.group, status=Membership.Status.ACTIVE, is_coordinator=True)
        return user

    # --- requests ---------------------------------------------------------------
    def make_draft(self, parent, *, start=None, end=None, radius=5, area=None, group=None):
        start = start or tomorrow(8)
        return create_draft(
            parent, group=group or self.group, area=area or self.center, radius_km=radius, start=start, end=end or start + timedelta(hours=3),
            children_count=1, age_bands="3-6", requirements="",
        )

    def login(self, user):
        self.client.force_login(user)
        return self.client
