"""Security review V-02: an approved caregiver must not stay approved or matchable after editing reviewed details."""

from django.urls import reverse

from accounts import services as account_services
from accounts.forms import CaregiverProfileForm
from accounts.models import CaregiverProfile, VerificationReview, VerificationStatus
from care import services
from care.models import CareRequest
from pilot.models import AuditEvent
from pilot.services import PilotError

from .base import PilotTestCase

V = VerificationStatus


class ProfileEditRequiresReReviewTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.admin, self.parent = self.make_admin(), self.make_parent()
        self.caregiver = self.make_caregiver(status=V.SUBMITTED, first_name="Dana", last_name="Levi")
        self.profile = self.caregiver.caregiver_profile
        self.profile.experience_years = 5
        self.profile.save()
        account_services.set_verification_status(self.profile, V.APPROVED, self.admin, checks=["interview", "identity_document"])
        self.draft = self.make_draft(self.parent)
        self.url = reverse("accounts:profile")

    def form_data(self, **changes):
        data = {
            "first_name": "Dana", "last_name": "Levi", "phone": self.caregiver.phone, "area": self.center.pk,
            "service_radius_km": 5, "experience_years": 5, "experience_summary": "synthetic",
        }
        data.update(changes)
        return data

    def edit(self, **changes):
        response = self.login(self.caregiver).post(self.url, self.form_data(**changes))
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["form"].errors)
        self.profile.refresh_from_db()
        self.caregiver.refresh_from_db()
        return response

    def matches(self):
        return [c.user for c in services.candidates_for_request(self.draft)]

    def test_baseline_approved_caregiver_is_matchable(self):
        self.assertEqual(self.matches(), [self.caregiver])

    def test_each_review_field_revokes_approval_and_removes_from_matches(self):
        changes = {
            "first_name": {"first_name": "Someone"}, "last_name": {"last_name": "Else"}, "area": {"area": self.near.pk},
            "experience_years": {"experience_years": 25}, "experience_summary": {"experience_summary": "certified nurse, 20 years"},
        }
        self.assertEqual(set(changes), set(account_services.REVIEW_FIELDS))  # every declared field is exercised
        for field, change in changes.items():
            with self.subTest(field=field):
                reset = {"verification_status": V.APPROVED, "area": self.center, "experience_years": 5, "experience_summary": "synthetic"}
                CaregiverProfile.objects.filter(pk=self.profile.pk).update(**reset)
                type(self.caregiver).objects.filter(pk=self.caregiver.pk).update(first_name="Dana", last_name="Levi")
                self.assertEqual(self.matches(), [self.caregiver])
                self.edit(**change)
                self.assertEqual(self.profile.verification_status, V.SUBMITTED)
                self.assertFalse(self.profile.is_approved)
                self.assertEqual(self.matches(), [])
                event = AuditEvent.objects.filter(action="caregiver.profile_edited").first()
                self.assertEqual((event.metadata["fields"], event.metadata["approval_revoked"], event.actor), ([field], True, self.caregiver))

    def test_the_new_name_never_reaches_parents_under_the_old_approval(self):
        self.edit(first_name="Mallory", last_name="Impostor")
        page = self.login(self.parent).get(reverse("care:request_detail", args=[self.draft.pk])).content.decode()
        data = self.client.get(reverse("care:candidates_json", args=[self.draft.pk])).json()
        self.assertNotIn("Mallory", page)
        self.assertEqual(data["candidates"], [])
        self.assertEqual(self.client.get(reverse("care:caregiver_profile", args=[self.draft.pk, self.caregiver.pk])).status_code, 404)
        self.assertFalse(account_services.review_summary(self.profile)["has_record"])  # the old review record no longer vouches for them

    def test_status_transition_and_old_and_new_values_are_recorded(self):
        self.edit(first_name="Mallory")
        review = VerificationReview.objects.filter(caregiver=self.profile).first()
        self.assertEqual((review.from_status, review.to_status, review.actor, review.checks), (V.APPROVED, V.SUBMITTED, self.caregiver, []))
        self.assertIn("Dana", review.note)
        self.assertIn("Mallory", review.note)
        transition = AuditEvent.objects.filter(action="verification.status_changed", actor=self.caregiver).first()
        self.assertEqual((transition.metadata["previous"], transition.metadata["new"]), (V.APPROVED, V.SUBMITTED))
        edited = AuditEvent.objects.get(action="caregiver.profile_edited")
        self.assertNotIn("Mallory", str(edited.metadata))  # the audit log names the fields, not the personal values
        admin_page = self.login(self.admin).get(reverse("ops:caregiver_detail", args=[self.profile.pk]))
        self.assertContains(admin_page, "Mallory")
        self.assertEqual(self.client.get(reverse("ops:dashboard")).context["counts"]["review_queue"], 1)

    def test_open_requests_with_the_caregiver_are_cancelled(self):
        sent = services.send_request(self.draft, self.parent, self.caregiver.pk)
        later = services.send_request(self.make_draft(self.parent, start=self.draft.end), self.parent, self.caregiver.pk)
        accepted = services.respond(later, self.caregiver, accept=True)
        self.edit(experience_summary="completely different claims")
        for req in (sent, accepted):
            req.refresh_from_db()
            self.assertEqual(req.status, CareRequest.Status.CANCELLED)
        with self.assertRaises(PilotError):
            services.respond(sent, self.caregiver, accept=True)

    def test_cannot_accept_or_be_sent_requests_until_re_approved(self):
        sent = services.send_request(self.draft, self.parent, self.caregiver.pk)
        CareRequest.objects.filter(pk=sent.pk).update(status=CareRequest.Status.SENT)
        self.edit(last_name="Changed")
        CareRequest.objects.filter(pk=sent.pk).update(status=CareRequest.Status.SENT, closed_at=None)  # even if a request somehow stayed open
        with self.assertRaises(PilotError):
            services.respond(CareRequest.objects.get(pk=sent.pk), self.caregiver, accept=True)
        with self.assertRaises(PilotError):
            services.send_request(self.make_draft(self.parent, start=self.draft.end), self.parent, self.caregiver.pk)

    def test_re_approval_needs_a_fresh_admin_decision_with_recorded_steps(self):
        self.edit(first_name="Dina")
        for actor in (self.caregiver, self.parent):
            with self.assertRaises(PilotError):
                account_services.set_verification_status(self.profile, V.APPROVED, actor, checks=["interview"])
        with self.assertRaises(PilotError):
            account_services.set_verification_status(self.profile, V.APPROVED, self.admin)  # the earlier ticks do not carry over
        with self.assertRaises(PilotError):
            account_services.submit_for_review(self.profile, self.caregiver)  # already waiting in the review queue
        self.assertEqual(self.matches(), [])
        account_services.set_verification_status(self.profile, V.APPROVED, self.admin, checks=["interview"])
        self.assertEqual(self.matches(), [self.caregiver])
        self.assertEqual([s["key"] for s in account_services.review_summary(self.profile)["steps"] if s["done"]], ["interview"])

    def test_fields_that_parents_never_see_do_not_revoke_approval(self):
        self.edit(phone="052-000-0000", service_radius_km=8)
        self.assertEqual(self.profile.verification_status, V.APPROVED)
        self.assertEqual(self.matches(), [self.caregiver])
        self.assertFalse(AuditEvent.objects.filter(action="caregiver.profile_edited").exists())

    def test_saving_without_real_changes_keeps_approval(self):
        self.edit()
        self.edit(first_name="  Dana ", experience_summary=" synthetic  ")
        self.assertEqual(self.profile.verification_status, V.APPROVED)
        self.assertEqual(self.matches(), [self.caregiver])

    def test_posted_status_field_cannot_keep_the_approval(self):
        self.edit(first_name="Mallory", verification_status=V.APPROVED, to_status=V.APPROVED)
        self.assertEqual(self.profile.verification_status, V.SUBMITTED)

    def test_edit_while_waiting_for_review_is_logged_for_the_reviewer(self):
        CaregiverProfile.objects.filter(pk=self.profile.pk).update(verification_status=V.SUBMITTED)
        self.edit(last_name="Renamed")
        self.assertEqual(self.profile.verification_status, V.SUBMITTED)
        review = VerificationReview.objects.filter(caregiver=self.profile).first()
        self.assertEqual((review.from_status, review.to_status), (V.SUBMITTED, V.SUBMITTED))
        self.assertIn("Renamed", review.note)
        self.assertFalse(AuditEvent.objects.get(action="caregiver.profile_edited").metadata["approval_revoked"])

    def test_suspended_or_rejected_status_is_never_improved_by_an_edit(self):
        for status, name in ((V.SUSPENDED, "Alpha"), (V.REJECTED, "Beta"), (V.NOT_STARTED, "Gamma")):
            CaregiverProfile.objects.filter(pk=self.profile.pk).update(verification_status=status)
            self.edit(first_name=name)
            self.assertEqual(self.profile.verification_status, status)
            self.assertEqual(self.matches(), [])

    def test_the_form_is_the_only_write_path_and_always_applies_the_rule(self):
        form = CaregiverProfileForm(self.form_data(first_name="Viaform"), instance=self.profile)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, V.SUBMITTED)
        self.assertTrue(form.approval_revoked)
        self.assertEqual(form.review_fields_changed, ["first_name"])
        self.assertEqual(set(CaregiverProfileForm.base_fields) - {"phone", "service_radius_km"}, set(account_services.REVIEW_FIELDS))

    def test_caregiver_is_warned_before_and_told_after(self):
        page = self.login(self.caregiver).get(self.url)
        for label in account_services.REVIEW_FIELDS.values():
            self.assertContains(page, label)
        response = self.client.post(self.url, self.form_data(first_name="Dina"), follow=True)
        self.assertContains(response, "האישור הוסר")
        self.assertFalse(response.context["ready"])

    def test_parent_profile_edits_are_unaffected(self):
        response = self.login(self.parent).post(self.url, {"first_name": "New", "last_name": "Parent", "phone": "", "area": self.center.pk})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.matches(), [self.caregiver])
