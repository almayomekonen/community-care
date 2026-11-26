"""Regression tests for the independent re-check (H-1 approval race, H-2 sign-in throttle, and related findings)."""

import os
import re
import subprocess
import sys
from unittest import mock

from django.conf import settings
from django.test import RequestFactory, override_settings
from django.urls import reverse

from accounts import ratelimit
from accounts import services as account_services
from accounts.forms import CaregiverProfileForm
from accounts.models import CaregiverProfile, VerificationStatus
from accounts.ratelimit import client_ip
from care import services
from integrations.http import ProviderError
from integrations.video import validate_meeting_link
from pilot.models import PilotConfiguration
from pilot.services import PilotError, set_kill_switch

from .base import PASSWORD, PilotTestCase

V = VerificationStatus


class ApprovalRaceTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.admin, self.parent = self.make_admin(), self.make_parent()
        self.caregiver = self.make_caregiver(first_name="Dana", last_name="Levi")
        self.profile = self.caregiver.caregiver_profile

    def data(self, **changes):
        base = {"first_name": "Dana", "last_name": "Levi", "phone": "", "area": self.center.pk, "service_radius_km": 5, "experience_years": 0}
        base["experience_summary"] = "synthetic"
        base.update(changes)
        return base

    def test_h1_stale_profile_save_cannot_undo_a_suspension(self):
        """The caregiver's request loaded the row while it was still 'approved'; the admin suspends; then the stale save lands."""
        stale = CaregiverProfile.objects.select_related("user").get(pk=self.profile.pk)
        form = CaregiverProfileForm(self.data(), instance=stale)  # a no-op edit, prepared before the decision
        self.assertTrue(form.is_valid(), form.errors)
        account_services.set_verification_status(self.profile, V.SUSPENDED, self.admin, "concern")
        form.save()
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, V.SUSPENDED)
        self.assertEqual(services.candidates_for_request(self.make_draft(self.parent)), [])

    def test_h1_stale_save_with_a_real_change_does_not_resurrect_or_downgrade_wrongly(self):
        stale = CaregiverProfile.objects.select_related("user").get(pk=self.profile.pk)
        form = CaregiverProfileForm(self.data(first_name="Other"), instance=stale)
        self.assertTrue(form.is_valid(), form.errors)
        account_services.set_verification_status(self.profile, V.SUSPENDED, self.admin)
        form.save()
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, V.SUSPENDED)  # judged on the current status, not the stale 'approved'
        self.assertFalse(form.approval_revoked)

    def test_h1_profile_save_writes_only_its_own_columns(self):
        stale = CaregiverProfile.objects.select_related("user").get(pk=self.profile.pk)
        CaregiverProfile.objects.filter(pk=self.profile.pk).update(unavailable_now=True, verification_status=V.NEEDS_REVIEW)
        form = CaregiverProfileForm(self.data(service_radius_km=7), instance=stale)
        self.assertTrue(form.is_valid())
        form.save()
        self.profile.refresh_from_db()
        self.assertEqual((self.profile.service_radius_km, self.profile.unavailable_now, self.profile.verification_status), (7, True, V.NEEDS_REVIEW))

    def test_h1_admin_decision_uses_the_current_status_not_the_page_it_was_loaded_from(self):
        stale = CaregiverProfile.objects.get(pk=self.profile.pk)  # looks 'approved'
        account_services.set_verification_status(self.profile, V.SUSPENDED, self.admin)
        account_services.set_verification_status(stale, V.REJECTED, self.admin)  # allowed from suspended, judged on the live row
        with self.assertRaises(PilotError):
            account_services.set_verification_status(stale, V.SUSPENDED, self.admin)  # stale copy says approved->suspended is fine; the live row is 'rejected'

    def test_approval_is_tied_to_what_the_reviewer_saw(self):
        fresh = self.make_caregiver(status=V.SUBMITTED, first_name="Noa", last_name="Bar")
        profile = fresh.caregiver_profile
        url = reverse("ops:caregiver_detail", args=[profile.pk])
        seen = self.login(self.admin).get(url).context["fingerprint"]
        fresh.first_name = "Someone"  # the caregiver edits after the admin opened the page
        fresh.save()
        self.client.post(url, {"to_status": V.APPROVED, "checks": ["interview"], "fingerprint": seen})
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, V.SUBMITTED)
        self.client.post(url, {"to_status": V.APPROVED, "checks": ["interview"]})  # a post without the fingerprint is refused too
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, V.SUBMITTED)
        self.client.post(url, {"to_status": V.APPROVED, "checks": ["interview"], "fingerprint": self.client.get(url).context["fingerprint"]})
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, V.APPROVED)

    def test_settings_form_cannot_switch_the_emergency_stop_off(self):
        stale = PilotConfiguration.load()  # loaded by a second admin's settings form
        set_kill_switch(self.admin, True, "incident")
        stale.request_expiry_minutes = 45
        stale.save(update_fields=["request_expiry_minutes", "retention_days", "consent_version"])
        self.assertTrue(PilotConfiguration.load().kill_switch_active)
        form = {"request_expiry_minutes": 50, "retention_days": 90, "consent_version": PilotConfiguration.load().consent_version}
        self.login(self.admin).post(reverse("ops:config_update"), form)
        config = PilotConfiguration.load()
        self.assertEqual((config.kill_switch_active, config.request_expiry_minutes), (True, 50))

    def test_profile_is_not_viewable_through_a_closed_request(self):
        req = services.send_request(self.make_draft(self.parent), self.parent, self.caregiver.pk)
        url = reverse("care:caregiver_profile", args=[req.pk, self.caregiver.pk])
        self.assertEqual(self.login(self.parent).get(url).status_code, 200)
        services.cancel(req, self.parent)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotContains(self.client.get(reverse("care:request_detail", args=[req.pk])), url)

    @override_settings(RATELIMIT_ENABLED=True)
    def test_profile_endpoint_is_rate_limited(self):
        self.login(self.caregiver)
        codes = [self.client.post(reverse("accounts:profile"), self.data()).status_code for _ in range(32)]
        self.assertEqual(codes[0], 302)
        self.assertEqual(codes[-1], 429)


@override_settings(RATELIMIT_ENABLED=True)
class LoginThrottleTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("accounts:login")

    def attempt(self, email, password, ip, client=None):
        return (client or self.client).post(self.url, {"username": email, "password": password}, REMOTE_ADDR=ip)

    def test_h2_rotating_addresses_hit_a_hard_per_account_cap(self):
        admin = self.make_admin()
        codes = [self.attempt(admin.email, f"guess-number-{i}", f"198.51.{i // 250}.{i % 250 + 1}").status_code for i in range(60)]
        self.assertEqual(codes.count(200), 20)  # only the cap's worth of passwords was ever checked
        self.assertEqual(set(codes[20:]), {429})
        # even the right password from yet another new address is refused while the account is under attack
        self.assertEqual(self.attempt(admin.email, PASSWORD, "203.0.113.200").status_code, 429)

    def test_h2_owner_on_a_known_device_is_not_locked_out_by_an_attack(self):
        from django.test import Client

        admin = self.make_admin()
        own_browser = Client()
        self.assertEqual(self.attempt(admin.email, PASSWORD, "192.0.2.10", own_browser).status_code, 302)  # signed in here before
        self.assertIn("known_device", own_browser.cookies)
        own_browser.post(reverse("accounts:logout"))
        for i in range(40):
            self.attempt(admin.email, f"guess-number-{i}", f"198.51.100.{i + 1}")
        self.assertEqual(self.attempt(admin.email, PASSWORD, "192.0.2.99", Client()).status_code, 429)  # an unknown browser is blocked
        self.assertEqual(self.attempt(admin.email, "one-typo-here", "192.0.2.10", own_browser).status_code, 200)  # a typo does not lock the owner out
        self.assertEqual(self.attempt(admin.email, PASSWORD, "192.0.2.10", own_browser).status_code, 302)

    def test_h2_known_device_cookie_cannot_be_forged_or_reused_for_another_account(self):
        from django.test import Client

        admin, parent = self.make_admin(), self.make_parent()
        attacker = Client()
        self.assertEqual(self.attempt(parent.email, PASSWORD, "192.0.2.50", attacker).status_code, 302)  # attacker's own account
        attacker.post(reverse("accounts:logout"))
        for i in range(25):
            self.attempt(admin.email, f"guess-number-{i}", f"198.51.100.{i + 1}")
        self.assertEqual(self.attempt(admin.email, PASSWORD, "192.0.2.50", attacker).status_code, 429)  # cookie is for a different account
        forged = Client()
        forged.cookies["known_device"] = "WyJhYmMiXQ:forged:signature"
        self.assertEqual(self.attempt(admin.email, PASSWORD, "192.0.2.51", forged).status_code, 429)
        cookie = attacker.cookies["known_device"]
        self.assertTrue(cookie["httponly"])

    def test_h2_known_device_still_obeys_the_per_visitor_limit(self):
        from django.test import Client

        parent = self.make_parent()
        browser = Client()
        self.attempt(parent.email, PASSWORD, "192.0.2.10", browser)
        browser.post(reverse("accounts:logout"))
        codes = [self.attempt(parent.email, f"guess-number-{i}", "192.0.2.10", browser).status_code for i in range(10)]
        self.assertEqual(codes, [200] * 8 + [429, 429])

    def test_counters_use_fixed_windows_and_never_touch_cache_incr(self):
        with mock.patch("accounts.ratelimit.time.time", return_value=1_000_000.0):
            for _ in range(3):
                ratelimit.hit("probe", "someone", 5, 900)
            self.assertEqual(ratelimit.count("probe", "someone", 900), 3)
        with mock.patch("accounts.ratelimit.time.time", return_value=1_000_000.0 + 901):
            self.assertEqual(ratelimit.count("probe", "someone", 900), 0)  # next window starts clean
        source = (settings.BASE_DIR / "accounts" / "ratelimit.py").read_text(encoding="utf-8")
        self.assertNotIn("cache.incr", source)  # the database cache shortens a counter's life on incr
        self.assertNotIn("someone", ratelimit._key("probe", "someone", 900))  # no personal data in cache keys

    def test_visitor_address_sources(self):
        request = RequestFactory().get("/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="6.6.6.6, 5.6.7.8", HTTP_FLY_CLIENT_IP="9.9.9.9")
        self.assertEqual(client_ip(request), "10.0.0.1")
        with override_settings(CLIENT_IP_HEADER="Fly-Client-IP"):
            self.assertEqual(client_ip(request), "9.9.9.9")
            self.assertEqual(client_ip(RequestFactory().get("/", REMOTE_ADDR="10.0.0.1")), "10.0.0.1")  # header absent: fall back, never crash
        with override_settings(TRUSTED_PROXY_COUNT=1):
            self.assertEqual(client_ip(request), "5.6.7.8")

    def test_production_refuses_to_start_without_an_explicit_visitor_address_setting(self):
        env = {k: v for k, v in os.environ.items() if k not in ("TRUSTED_PROXY_COUNT", "CLIENT_IP_HEADER")}
        env.update(DEBUG="false", SECRET_KEY="k" * 64, ALLOWED_HOSTS="pilot.example.org", CACHE_BACKEND="database", NOTIFICATION_PROVIDER="email",
                   EMAIL_HOST="smtp.example.org", DATABASE_URL="sqlite:///never-created.sqlite3", TRUSTED_PROXY_COUNT="", CLIENT_IP_HEADER="")
        code = "import django, os; os.environ['DJANGO_SETTINGS_MODULE']='config.settings'; from django.conf import settings; settings.DEBUG"
        refused = subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env=env, capture_output=True, text=True)
        self.assertIn("CLIENT_IP_HEADER or TRUSTED_PROXY_COUNT", refused.stderr)
        env["TRUSTED_PROXY_COUNT"] = "0"
        accepted = subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env=env, capture_output=True, text=True)
        self.assertEqual(accepted.returncode, 0, accepted.stderr[-300:])

    def test_dockerfile_build_step_satisfies_the_production_start_up_checks(self):
        # The image's collectstatic step runs with DEBUG off, so every start-up check must pass with
        # exactly the values the Dockerfile sets (a missing one breaks `fly deploy` at build time).
        dockerfile = (settings.BASE_DIR / "Dockerfile").read_text(encoding="utf-8").replace("\\\n", " ")
        step = next(line for line in dockerfile.splitlines() if "collectstatic" in line)
        build_env = dict(re.findall(r"\b([A-Z_]+)=(\S+)", step.split("python manage.py")[0]))
        env = {k: v for k, v in os.environ.items() if k not in ("TRUSTED_PROXY_COUNT", "CLIENT_IP_HEADER", "DATABASE_URL")}
        env.update(TRUSTED_PROXY_COUNT="", CLIENT_IP_HEADER="", DATABASE_URL="sqlite:///never-created.sqlite3")  # keep a local .env out of it
        env.update(build_env)
        code = "import django, os; os.environ['DJANGO_SETTINGS_MODULE']='config.settings'; from django.conf import settings; settings.DEBUG"
        result = subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr[-300:])


class MeetingLinkValidationTests(PilotTestCase):
    def test_tricky_links_are_refused(self):
        bad = ["https://evil.example\\@zoom.us/j/1", "https://user:pw@zoom.us/j/1", "https://evil.example@zoom.us/j/1", "https://zoom.us/j/1\r\nX: y",
               "https://zoom.us/j/1 extra", "https://zoom.us.evil.example/j/1", "http://zoom.us/j/1", "//zoom.us/j/1", "https://zoom.us/" + "a" * 600,
               "https://evil.example\uff0fzoom.us/", "https://zoom.us:notaport/j/1", "https://[zoom.us/j/1"]
        for url in bad:
            with self.assertRaises(ProviderError, msg=url):
                validate_meeting_link(url)
        for good in ("https://zoom.us/j/123456789?pwd=abcDEF", "https://us02web.zoom.us/j/123"):
            self.assertEqual(validate_meeting_link(good), good)
