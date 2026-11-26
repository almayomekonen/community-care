import re

from django.core import mail
from django.test import override_settings
from django.urls import reverse

from accounts import services
from accounts.models import EmailVerificationCode, User
from pilot.models import AuditEvent
from pilot.services import PilotError

from .base import PASSWORD, PilotTestCase


class SignupAndVerificationTests(PilotTestCase):
    def _signup(self, role="parent", email="new@test.invalid"):
        return self.client.post(reverse("accounts:signup"), {
            "role": role, "first_name": "Noa", "last_name": "Synthetic", "email": email, "phone": "", "password": PASSWORD,
        })

    def test_signup_creates_unverified_account_with_profile_and_no_real_email(self):
        with self.assertLogs("pilot.notifications", level="INFO") as logs:
            response = self._signup()
        self.assertRedirects(response, reverse("accounts:verify_email"))
        user = User.objects.get(email="new@test.invalid")
        self.assertFalse(user.email_verified)
        self.assertTrue(hasattr(user, "parent_profile"))
        self.assertEqual(mail.outbox, [])  # console provider never sends
        code = re.search(r"\b(\d{6})\b", logs.output[0]).group(1)
        self.assertNotIn(code, EmailVerificationCode.objects.get(user=user).code_hash)  # stored hashed
        self.client.post(reverse("accounts:verify_email"), {"code": code})
        user.refresh_from_db()
        self.assertTrue(user.email_verified)

    def test_wrong_codes_are_rejected_and_capped(self):
        user = self.make_parent(email_verified_at=None)
        with self.assertLogs("pilot.notifications", level="INFO") as logs:
            services.send_email_code(user)
        real = re.search(r"\b(\d{6})\b", logs.output[0]).group(1)
        wrong = "000000" if real != "000000" else "111111"
        for _ in range(services.MAX_CODE_ATTEMPTS):
            self.assertFalse(services.verify_email_code(user, wrong))
        self.assertFalse(services.verify_email_code(user, real))  # locked after too many attempts

    def test_cannot_self_register_as_admin_or_coordinator(self):
        for role in ("admin", "coordinator"):
            self._signup(role=role, email=f"{role}@test.invalid")
            self.assertFalse(User.objects.filter(email=f"{role}@test.invalid").exists())
            with self.assertRaises(PilotError):
                services.create_account(email=f"x{role}@test.invalid", password=PASSWORD, first_name="a", last_name="b", role=role)

    def test_weak_password_rejected_with_hebrew_error(self):
        response = self.client.post(reverse("accounts:signup"), {
            "role": "parent", "first_name": "Noa", "last_name": "S", "email": "weak@test.invalid", "password": "12345",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(email="weak@test.invalid").exists())
        self.assertRegex(response.content.decode(), r"[֐-׿]")

    def test_login_with_email_and_password(self):
        user = self.make_parent()
        response = self.client.post(reverse("accounts:login"), {"username": user.email.upper(), "password": PASSWORD})
        self.assertRedirects(response, reverse("home"))
        self.client.logout()
        self.assertEqual(self.client.post(reverse("accounts:login"), {"username": user.email, "password": "nope-nope-nope"}).status_code, 200)

    @override_settings(RATELIMIT_ENABLED=True)
    def test_login_is_rate_limited(self):
        statuses = [self.client.post(reverse("accounts:login"), {"username": "a@test.invalid", "password": "x"}).status_code for _ in range(12)]
        self.assertEqual(statuses[0], 200)
        self.assertEqual(statuses[-1], 429)

    def test_password_is_not_in_audit_log(self):
        self._signup()
        self.assertFalse(any(PASSWORD in str(e.metadata) for e in AuditEvent.objects.all()))


class RoleAccessTests(PilotTestCase):
    PARENT_ONLY = ["care:request_new"]
    CAREGIVER_ONLY = ["care:availability", "accounts:verification"]
    ADMIN_ONLY = ["ops:dashboard", "ops:caregivers", "ops:users", "ops:groups", "ops:requests", "ops:audit"]

    def test_anonymous_is_redirected_to_login_everywhere(self):
        for name in self.PARENT_ONLY + self.CAREGIVER_ONLY + self.ADMIN_ONLY + ["care:request_list", "pilot:join", "pilot:coordinator", "accounts:consent"]:
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 302, name)
            self.assertIn(reverse("accounts:login"), response["Location"])

    def test_role_matrix_is_enforced_on_the_server(self):
        people = {"parent": self.make_parent(), "caregiver": self.make_caregiver(), "coordinator": self.make_coordinator(), "admin": self.make_admin()}
        allowed = {"parent": self.PARENT_ONLY, "caregiver": self.CAREGIVER_ONLY, "admin": self.ADMIN_ONLY, "coordinator": ["pilot:coordinator"]}
        every = self.PARENT_ONLY + self.CAREGIVER_ONLY + self.ADMIN_ONLY + ["pilot:coordinator"]
        for role, user in people.items():
            self.login(user)
            for name in every:
                expected = 200 if name in allowed[role] else 403
                self.assertEqual(self.client.get(reverse(name)).status_code, expected, f"{role} -> {name}")

    def test_admin_actions_reject_non_admins_even_by_direct_post(self):
        victim = self.make_caregiver()
        self.login(self.make_parent())
        posts = [
            (reverse("ops:kill_switch"), {"active": "1"}), (reverse("ops:flag_set"), {"key": "discovery", "enabled": "0"}),
            (reverse("ops:user_suspend", args=[victim.pk]), {"suspended": "1"}), (reverse("ops:export_requests"), {}),
            (reverse("ops:caregiver_detail", args=[victim.caregiver_profile.pk]), {"to_status": "rejected"}),
        ]
        for url, data in posts:
            self.assertEqual(self.client.post(url, data).status_code, 403, url)
        victim.refresh_from_db()
        self.assertFalse(victim.is_suspended)

    def test_staff_flag_without_admin_role_is_not_enough(self):
        self.login(self.make_parent(is_staff=True))
        self.assertEqual(self.client.get(reverse("ops:dashboard")).status_code, 403)

    def test_suspended_user_is_locked_out_but_can_sign_out(self):
        user = self.make_parent(is_suspended=True)
        self.login(user)
        for name in ("home", "care:request_list", "accounts:profile"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)
        self.assertEqual(self.client.post(reverse("accounts:logout")).status_code, 302)

    def test_state_changing_urls_reject_get(self):
        self.login(self.make_admin())
        for name in ("ops:kill_switch", "ops:flag_set", "ops:export_requests"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 405)

    def test_csrf_is_enforced(self):
        from django.test import Client

        client = Client(enforce_csrf_checks=True)
        client.force_login(self.make_admin())
        self.assertEqual(client.post(reverse("ops:kill_switch"), {"active": "1"}).status_code, 403)
