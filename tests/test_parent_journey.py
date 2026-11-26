"""The parent journey of the product vision: need -> matches -> profile -> introduction call -> decision."""

from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from accounts import services as account_services
from accounts.models import VerificationReview, VerificationStatus
from care import services
from care.models import CareRequest, VideoMeeting
from pilot.models import AuditEvent
from pilot.services import PilotError

from .base import PilotTestCase

V = VerificationStatus
ZOOM = {"VIDEO_PROVIDER": "zoom", "ZOOM_ACCOUNT_ID": "a", "ZOOM_CLIENT_ID": "c", "ZOOM_CLIENT_SECRET": "s-PLACEHOLDER", "ZOOM_HOST_USER": "host@test.invalid"}
FORBIDDEN_CLAIMS = ("בדיקת רקע בוצעה", "ללא עבר פלילי", "נבדק/ה ובטוח/ה", "מאומת/ת ובטוח/ה", "background check passed", "verified safe")


class ReviewRecordTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.admin, self.parent = self.make_admin(), self.make_parent()
        self.caregiver = self.make_caregiver(status=V.NOT_STARTED)
        self.profile = self.caregiver.caregiver_profile
        account_services.submit_for_review(self.profile, self.caregiver)

    def test_approval_requires_at_least_one_recorded_step(self):
        with self.assertRaises(PilotError):
            account_services.set_verification_status(self.profile, V.APPROVED, self.admin)
        with self.assertRaises(PilotError):
            account_services.set_verification_status(self.profile, V.APPROVED, self.admin, checks=["criminal_record", "made_up"])  # unknown keys are dropped
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, V.SUBMITTED)

    def test_only_ticked_steps_are_reported_as_done(self):
        account_services.set_verification_status(self.profile, V.APPROVED, self.admin, "internal words", checks=["interview", "made_up"])
        self.assertEqual(VerificationReview.objects.filter(caregiver=self.profile).first().checks, ["interview"])
        summary = account_services.review_summary(self.profile)
        self.assertEqual({s["key"]: s["done"] for s in summary["steps"]}, {"identity_document": False, "interview": True, "references": False, "community_known": False})
        self.assertTrue(summary["is_approved"] and summary["submitted_at"] and summary["reviewed_at"] and summary["approved_at"])
        self.assertTrue(AuditEvent.objects.filter(action="verification.status_changed", metadata__checks=["interview"]).exists())

    def test_submitted_is_not_reviewed_and_reviewed_record_disappears_when_approval_is_lost(self):
        summary = account_services.review_summary(self.profile)
        self.assertTrue(summary["submitted_at"])
        self.assertFalse(summary["reviewed_at"] or summary["approved_at"] or summary["has_record"])
        account_services.set_verification_status(self.profile, V.APPROVED, self.admin, checks=["interview"])
        account_services.set_verification_status(self.profile, V.SUSPENDED, self.admin)
        summary = account_services.review_summary(self.profile)
        self.assertFalse(summary["is_approved"] or summary["has_record"])

    def test_no_configured_step_or_copy_claims_a_background_check(self):
        text = " ".join(settings.PILOT_REVIEW_STEPS.values())
        for word in ("רקע", "פלילי", "משטרה"):
            self.assertNotIn(word, text)
        self.assertIn("רישום פלילי או בדיקת רקע", settings.PILOT_NOT_CHECKED)

    def test_admin_form_records_checks_through_the_page(self):
        url = reverse("ops:caregiver_detail", args=[self.profile.pk])
        self.assertContains(self.login(self.admin).get(url), 'name="checks"')
        seen = self.client.get(url).context["fingerprint"]
        self.client.post(url, {"to_status": V.APPROVED, "fingerprint": seen})  # nothing ticked
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, V.SUBMITTED)
        self.client.post(url, {"to_status": V.APPROVED, "checks": ["identity_document", "interview"], "fingerprint": seen})
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, V.APPROVED)


class CaregiverProfileTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.admin, self.parent = self.make_admin(), self.make_parent()
        self.caregiver = self.make_caregiver(status=V.SUBMITTED)
        account_services.set_verification_status(self.caregiver.caregiver_profile, V.APPROVED, self.admin, "private reviewer note", checks=["interview"])
        self.draft = self.make_draft(self.parent)
        self.url = reverse("care:caregiver_profile", args=[self.draft.pk, self.caregiver.pk])

    def test_profile_shows_what_was_reviewed_and_what_was_not(self):
        html = self.login(self.parent).get(self.url).content.decode()
        self.assertIn(self.caregiver.public_name, html)
        self.assertIn(settings.PILOT_REVIEW_STEPS["interview"], html)
        self.assertIn("לא בוצע", html)  # steps that were not ticked are shown as not done
        for item in settings.PILOT_NOT_CHECKED:
            self.assertIn(item, html)
        self.assertIn("דיווח עצמי", html)
        self.assertIn("ללא העברת ילדים בפועל", html)
        for secret in (self.caregiver.email, self.caregiver.last_name, self.caregiver.phone, "private reviewer note", self.admin.first_name, self.admin.email):
            self.assertNotIn(secret, html)
        for claim in FORBIDDEN_CLAIMS:
            self.assertNotIn(claim, html)

    def test_profile_is_reachable_only_through_the_parents_own_matching_request(self):
        other_parent = self.make_parent()
        self.assertEqual(self.login(other_parent).get(self.url).status_code, 404)
        own_request_other_caregiver = reverse("care:caregiver_profile", args=[self.make_draft(other_parent).pk, self.make_caregiver(status=V.SUBMITTED).pk])
        self.assertEqual(self.client.get(own_request_other_caregiver).status_code, 404)  # not approved, so not a match
        self.assertEqual(self.login(self.make_caregiver()).get(self.url).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_profile_disappears_when_the_caregiver_stops_matching_and_returns_after_sending(self):
        self.caregiver.caregiver_profile.unavailable_now = True
        self.caregiver.caregiver_profile.save()
        self.assertEqual(self.login(self.parent).get(self.url).status_code, 404)
        self.caregiver.caregiver_profile.unavailable_now = False
        self.caregiver.caregiver_profile.save()
        services.send_request(self.draft, self.parent, self.caregiver.pk)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["can_send"])

    def test_matches_link_to_the_profile_and_show_marked_availability(self):
        html = self.login(self.parent).get(reverse("care:request_detail", args=[self.draft.pk])).content.decode()
        self.assertIn(self.url, html)
        self.assertIn("סימנ/ה זמינות", html)
        self.assertIn("מה נבדק ומה לא?", html)
        for claim in FORBIDDEN_CLAIMS:
            self.assertNotIn(claim, html)


class IntroductionAndDecisionTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.parent, self.caregiver, self.admin = self.make_parent(), self.make_caregiver(), self.make_admin()
        self.req = services.send_request(self.make_draft(self.parent), self.parent, self.caregiver.pk)
        self.url = reverse("care:request_detail", args=[self.req.pk])
        self.action = reverse("care:request_action", args=[self.req.pk])

    def accept(self):
        self.req = services.respond(self.req, self.caregiver, accept=True)

    def test_introduction_can_only_be_requested_by_the_parent_after_the_caregiver_is_available(self):
        with self.assertRaises(PilotError):
            services.request_intro(self.req, self.parent)  # caregiver has not answered yet
        self.accept()
        with self.assertRaises(PilotError):
            services.request_intro(self.req, self.caregiver)
        with self.assertRaises(PilotError):
            services.request_intro(self.req, self.parent, timezone.now() - timedelta(hours=1))
        with self.assertRaises(PilotError):
            services.request_intro(self.req, self.parent, self.req.start + timedelta(hours=1))

    def test_manual_flow_request_then_admin_link_then_both_can_join(self):
        self.accept()
        when = timezone.now() + timedelta(hours=2)
        self.login(self.parent).post(self.action, {"action": "intro_request", "when": timezone.localtime(when).strftime("%Y-%m-%dT%H:%M")})
        self.req.refresh_from_db()
        self.assertIsNotNone(self.req.intro_requested_at)
        self.assertAlmostEqual(self.req.intro_time.timestamp(), when.timestamp(), delta=60)
        self.assertEqual(VideoMeeting.objects.count(), 0)  # nothing is invented while waiting for a link
        self.assertContains(self.client.get(self.url), "צוות הפיילוט יוסיף קישור")
        self.assertContains(self.login(self.caregiver).get(self.url), "ההורה ביקש/ה שיחת היכרות")
        dashboard = self.login(self.admin).get(reverse("ops:dashboard"))
        self.assertEqual(dashboard.context["counts"]["intro_waiting"], 1)
        self.client.post(reverse("ops:request_manual_link", args=[self.req.pk]), {"url": "https://zoom.us/j/5550001"})
        meeting = VideoMeeting.objects.get()
        self.assertEqual(meeting.scheduled_for, self.req.intro_time)
        self.assertEqual(self.client.get(reverse("ops:dashboard")).context["counts"]["intro_waiting"], 0)
        for person in (self.parent, self.caregiver):
            self.assertContains(self.login(person).get(self.url), reverse("care:video_join", args=[self.req.pk]))
        self.assertTrue(AuditEvent.objects.filter(action="intro.requested", actor=self.parent).exists())

    @override_settings(**ZOOM)
    def test_zoom_flow_creates_a_short_unrecorded_meeting_on_the_parents_request(self):
        self.accept()
        when = timezone.now() + timedelta(hours=3)
        responses = [{"access_token": "t"}, {"id": 42, "join_url": "https://zoom.us/j/42"}]
        with mock.patch("integrations.video.request_json", side_effect=responses) as call:
            self.login(self.parent).get(self.url)
            self.assertEqual(call.call_count, 0)
            services.request_intro(self.req, self.parent, when)
        body = call.call_args_list[1].kwargs["body"]
        self.assertEqual((body["duration"], body["settings"]["auto_recording"]), (settings.INTRO_CALL_MINUTES, "none"))
        self.assertEqual(body["start_time"], timezone.localtime(when).strftime("%Y-%m-%dT%H:%M:%S"))
        self.assertEqual(VideoMeeting.objects.get().join_url, "https://zoom.us/j/42")

    def test_decision_belongs_to_the_parent(self):
        self.accept()
        for actor in (self.caregiver, self.make_parent()):
            with self.assertRaises(PilotError):
                services.complete_dry_run(self.req, actor)
        caregiver_page = self.login(self.caregiver).get(self.url)
        self.assertNotContains(caregiver_page, 'value="proceed"')
        parent_page = self.login(self.parent).get(self.url)
        self.assertContains(parent_page, 'value="proceed"')
        self.assertContains(parent_page, "לא להמשיך")
        self.client.post(self.action, {"action": "proceed"})
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, CareRequest.Status.DRY_RUN_COMPLETED)

    def test_proceeding_ends_at_the_safety_gate(self):
        self.accept()
        services.complete_dry_run(self.req, self.parent)
        self.req.refresh_from_db()
        self.assertEqual(self.req.mode, CareRequest.Mode.DRY_RUN)
        self.assertIs(settings.REAL_HANDOVER_ENABLED, False)
        html = self.login(self.parent).get(self.url).content.decode()
        self.assertIn("אין להעביר ילד/ה על סמך התיאום הזה", html)
        for hint in ("כתובת למסירה", "שעת איסוף", "תשלום", 'name="address"'):
            self.assertNotIn(hint, html)

    def test_parent_can_decide_not_to_proceed(self):
        self.accept()
        self.login(self.parent).post(self.action, {"action": "cancel"})
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, CareRequest.Status.CANCELLED)


class NeutralWordingTests(PilotTestCase):
    def test_placeholder_brand_is_gone_and_name_is_configurable(self):
        parent = self.make_parent()
        self.make_caregiver()
        pages = [self.client.get(reverse("home")), self.client.get(reverse("manifest")), self.login(parent).get(reverse("home")),
                 self.client.get(reverse("care:request_new")), self.client.get(reverse("what_we_check"))]
        for response in pages:
            self.assertNotIn("גיבוי לגן", response.content.decode())
        self.assertContains(pages[2], settings.PRODUCT_NAME)
        with override_settings(PRODUCT_NAME="שם זמני אחר"):
            self.assertContains(self.client.get(reverse("home")), "שם זמני אחר")

    def test_parent_home_leads_with_the_urgent_need(self):
        response = self.login(self.make_parent()).get(reverse("home"))
        self.assertContains(response, "אני צריך/ה השגחה")
        self.assertContains(response, "ללא העברת ילדים בפועל")
