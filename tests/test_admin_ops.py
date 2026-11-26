from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from accounts import services as account_services
from accounts.models import VerificationDocument, VerificationReview, VerificationStatus
from care import services
from care.models import CareRequest
from pilot.models import AuditEvent, FeatureFlag, Invitation, Membership
from pilot.services import PilotError, create_invitation, redeem_invitation, set_flag

from .base import PilotTestCase

V = VerificationStatus
PDF = b"%PDF-1.4 synthetic test file"


class VerificationWorkflowTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.admin, self.parent = self.make_admin(), self.make_parent()
        self.caregiver = self.make_caregiver(status=V.NOT_STARTED)
        self.profile = self.caregiver.caregiver_profile

    def test_submit_then_admin_approves_and_caregiver_becomes_discoverable(self):
        draft = self.make_draft(self.parent)
        self.login(self.caregiver).post(reverse("accounts:verification"), {"action": "submit"})
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, V.SUBMITTED)
        self.assertEqual(services.candidates_for_request(draft), [])
        page = self.login(self.admin).get(reverse("ops:caregiver_detail", args=[self.profile.pk]))
        data = {"to_status": V.APPROVED, "note": "internal", "checks": ["interview", "references"], "fingerprint": page.context["fingerprint"]}
        self.client.post(reverse("ops:caregiver_detail", args=[self.profile.pk]), data)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, V.APPROVED)
        self.assertEqual([c.user for c in services.candidates_for_request(draft)], [self.caregiver])
        review = VerificationReview.objects.filter(caregiver=self.profile).first()
        self.assertEqual((review.from_status, review.to_status, review.actor), (V.SUBMITTED, V.APPROVED, self.admin))
        self.assertTrue(AuditEvent.objects.filter(action="verification.status_changed", actor=self.admin).exists())

    def test_only_an_admin_can_decide(self):
        account_services.submit_for_review(self.profile, self.caregiver)
        for actor in (self.caregiver, self.parent, self.make_coordinator()):
            with self.assertRaises(PilotError):
                account_services.set_verification_status(self.profile, V.APPROVED, actor, checks=["interview"])
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, V.SUBMITTED)

    def test_caregiver_cannot_approve_self_through_any_form(self):
        self.login(self.caregiver)
        self.client.post(reverse("accounts:verification"), {"action": "submit", "verification_status": "approved", "to_status": "approved"})
        self.client.post(reverse("accounts:profile"), {
            "first_name": "A", "last_name": "B", "area": self.center.pk, "service_radius_km": 3, "experience_years": 1,
            "experience_summary": "x", "verification_status": "approved",
        })
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, V.SUBMITTED)

    def test_invalid_transitions_are_rejected(self):
        with self.assertRaises(PilotError):
            account_services.set_verification_status(self.profile, V.APPROVED, self.admin)  # nothing was submitted
        with self.assertRaises(PilotError):
            account_services.submit_for_review(self.profile, self.parent)
        account_services.submit_for_review(self.profile, self.caregiver)
        with self.assertRaises(PilotError):
            account_services.submit_for_review(self.profile, self.caregiver)
        with self.assertRaises(PilotError):
            account_services.set_verification_status(self.profile, "made_up", self.admin)

    def test_losing_approval_cancels_open_requests(self):
        approved = self.make_caregiver()
        req = services.respond(services.send_request(self.make_draft(self.parent), self.parent, approved.pk), approved, accept=True)
        account_services.set_verification_status(approved.caregiver_profile, V.SUSPENDED, self.admin, "concern raised")
        req.refresh_from_db()
        self.assertEqual(req.status, CareRequest.Status.CANCELLED)
        self.assertEqual(services.candidates_for_request(self.make_draft(self.parent)), [])


class SuspensionTests(PilotTestCase):
    def test_suspension_hides_caregiver_cancels_requests_and_is_audited(self):
        admin, parent, caregiver = self.make_admin(), self.make_parent(), self.make_caregiver()
        req = services.send_request(self.make_draft(parent), parent, caregiver.pk)
        self.login(admin).post(reverse("ops:user_suspend", args=[caregiver.pk]), {"suspended": "1", "reason": "test"})
        caregiver.refresh_from_db()
        req.refresh_from_db()
        self.assertTrue(caregiver.is_suspended)
        self.assertEqual(req.status, CareRequest.Status.CANCELLED)
        self.assertEqual(services.candidates_for_request(self.make_draft(parent)), [])
        self.assertTrue(AuditEvent.objects.filter(action="account.suspended", actor=admin, target_id=str(caregiver.pk)).exists())
        self.client.post(reverse("ops:user_suspend", args=[caregiver.pk]), {"suspended": "0"})
        self.assertEqual(len(services.candidates_for_request(self.make_draft(parent))), 1)

    def test_admin_cannot_suspend_self_and_non_admin_cannot_suspend(self):
        admin, parent = self.make_admin(), self.make_parent()
        with self.assertRaises(PilotError):
            account_services.set_suspended(admin, True, admin)
        with self.assertRaises(PilotError):
            account_services.set_suspended(admin, True, parent)

    def test_suspended_parent_cannot_request(self):
        admin, parent = self.make_admin(), self.make_parent()
        account_services.set_suspended(parent, True, admin)
        with self.assertRaises(PilotError):
            self.make_draft(parent)


class GroupsAndInvitationsTests(PilotTestCase):
    def test_invitation_join_is_role_bound_single_use_and_revocable(self):
        admin = self.make_admin()
        invitation = create_invitation(admin, self.group, Invitation.Role.PARENT)
        parent, caregiver, second = self.make_parent(ready=False), self.make_caregiver(ready=False), self.make_parent(ready=False)
        with self.assertRaises(PilotError):
            redeem_invitation(caregiver, invitation.code)  # wrong role
        self.login(parent).post(reverse("pilot:join"), {"action": "code", "code": invitation.code})
        self.assertEqual(Membership.objects.get(user=parent).status, Membership.Status.ACTIVE)
        with self.assertRaises(PilotError):
            redeem_invitation(second, invitation.code)  # already used
        revoked = create_invitation(admin, self.group, Invitation.Role.PARENT)
        self.login(admin).post(reverse("ops:group_detail", args=[self.group.pk]), {"action": "revoke", "invitation": revoked.pk})
        with self.assertRaises(PilotError):
            redeem_invitation(second, revoked.code)

    def test_join_without_code_waits_for_admin_approval(self):
        admin, parent = self.make_admin(), self.make_parent(ready=False)
        self.login(parent).post(reverse("pilot:join"), {"action": "request", "group": self.group.pk})
        membership = Membership.objects.get(user=parent)
        self.assertEqual(membership.status, Membership.Status.PENDING)
        self.assertIsNotNone(services.participant_block_reason(parent))
        self.login(admin).post(reverse("ops:group_detail", args=[self.group.pk]), {"action": "membership", "membership": membership.pk, "status": "active"})
        membership.refresh_from_db()
        self.assertEqual(membership.status, Membership.Status.ACTIVE)

    def test_coordinator_can_invite_only_into_own_group(self):
        from pilot.models import PilotGroup

        other = PilotGroup.objects.create(name="Not mine")
        self.login(self.make_coordinator())
        self.assertEqual(self.client.post(reverse("pilot:coordinator_invite", args=[self.group.pk]), {"role": "parent"}).status_code, 302)
        self.assertEqual(self.client.post(reverse("pilot:coordinator_invite", args=[other.pk]), {"role": "parent"}).status_code, 403)
        self.assertEqual(Invitation.objects.filter(group=other).count(), 0)
        self.assertEqual(Invitation.objects.filter(group=self.group).count(), 1)


class DocumentsAndExportTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.admin, self.caregiver = self.make_admin(), self.make_caregiver(status=V.NOT_STARTED)

    def upload(self, name="id.pdf", content=PDF):
        return self.client.post(reverse("accounts:verification"), {"action": "upload", "kind": "identity", "file": SimpleUploadedFile(name, content)})

    def test_upload_is_off_by_default(self):
        self.login(self.caregiver)
        self.upload()
        self.assertEqual(VerificationDocument.objects.count(), 0)

    def test_upload_goes_to_private_storage_and_only_admin_can_read_it(self):
        from django.conf import settings

        set_flag(self.admin, FeatureFlag.Key.DOCUMENT_UPLOAD, True)
        self.login(self.caregiver)
        self.upload()
        document = VerificationDocument.objects.get()
        self.assertTrue(document.file.path.startswith(str(settings.PRIVATE_STORAGE_ROOT)))
        self.assertNotIn(str(settings.BASE_DIR / "static"), document.file.path)
        self.assertNotIn("id.pdf", document.file.name)  # original file name is not kept
        with self.assertRaises(ValueError):
            _ = document.file.url
        url = reverse("ops:document_download", args=[document.pk])
        for user in (self.caregiver, self.make_parent(), self.make_coordinator()):
            self.assertEqual(self.login(user).get(url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)
        response = self.login(self.admin).get(url)
        self.assertEqual(b"".join(response.streaming_content), PDF)
        self.assertTrue(AuditEvent.objects.filter(action="verification.document_viewed", actor=self.admin).exists())

    def test_wrong_type_or_disguised_file_is_rejected(self):
        set_flag(self.admin, FeatureFlag.Key.DOCUMENT_UPLOAD, True)
        self.login(self.caregiver)
        self.upload("run.exe", b"MZ....")
        self.upload("fake.pdf", b"<html>not a pdf</html>")
        self.assertEqual(VerificationDocument.objects.count(), 0)

    def test_export_is_minimal_admin_only_and_audited(self):
        parent = self.make_parent()
        approved = self.make_caregiver()
        req = services.respond(services.send_request(self.make_draft(parent), parent, approved.pk), approved, accept=True)
        services.post_message(req, parent, "private words")
        response = self.login(self.admin).post(reverse("ops:export_requests"))
        body = response.content.decode()
        self.assertIn("request_id,group_id,status", body)
        for secret in (parent.email, parent.first_name, parent.last_name, approved.email, approved.last_name, "private words", parent.phone):
            self.assertNotIn(secret, body)
        self.assertTrue(AuditEvent.objects.filter(action="export.requests", actor=self.admin).exists())

    def test_there_is_no_impersonation_endpoint(self):
        from ops.urls import urlpatterns

        names = " ".join(pattern.name for pattern in urlpatterns)
        for word in ("impersonat", "login_as", "hijack"):
            self.assertNotIn(word, names)

    def test_audit_log_is_append_only(self):
        event = AuditEvent.objects.create(action="x")
        event.action = "y"
        with self.assertRaises(ValueError):
            event.save()
