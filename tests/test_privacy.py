import io

from django.urls import reverse

from accounts.models import User
from care import services
from care.models import AvailabilityWindow, CareRequest
from care.views import _candidate_payload
from pilot.models import ConsentRecord
from pilot.services import PilotError, has_active_consent

from .base import PASSWORD, PilotTestCase


class PrivacyBoundaryTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.parent = self.make_parent()
        self.caregiver = self.make_caregiver(area=self.near)
        self.draft = self.make_draft(self.parent)

    def private_strings(self, user):
        return [user.email, user.last_name, user.phone]

    def test_parent_sees_only_minimal_caregiver_details_before_acceptance(self):
        page = self.login(self.parent).get(reverse("care:request_detail", args=[self.draft.pk])).content.decode()
        data = self.client.get(reverse("care:candidates_json", args=[self.draft.pk])).content.decode()
        self.assertIn(self.caregiver.public_name, page)
        for secret in self.private_strings(self.caregiver):
            self.assertNotIn(secret, page)
            self.assertNotIn(secret, data)

    def test_candidate_payload_has_a_fixed_minimal_shape(self):
        (candidate,) = services.candidates_for_request(self.draft)
        payload = _candidate_payload(candidate)
        self.assertEqual(set(payload), {"id", "name", "area", "distance_km", "experience_years", "lat", "lng", "reasons"})
        self.assertEqual(payload["name"], f"{self.caregiver.first_name} {self.caregiver.last_name[0]}.")
        area = self.caregiver.caregiver_profile.area
        self.assertLess(abs(payload["lat"] - area.lat), 0.01)  # an area-level point; no address exists in the system at all

    def test_no_exact_address_or_child_record_exists_in_the_data_model(self):
        from django.apps import apps

        fields = {f"{m.__name__}.{f.name}".lower() for m in apps.get_models() for f in m._meta.get_fields()}
        for forbidden in ("address", "street", "child_name", "birth", "medical", "kindergarten", "school"):
            self.assertFalse([f for f in fields if forbidden in f], forbidden)
        self.assertNotIn("child", {m.__name__.lower() for m in apps.get_models()})

    def test_unapproved_caregivers_are_never_exposed(self):
        hidden = self.make_caregiver(status="submitted", first_name="Hiddenperson")
        page = self.login(self.parent).get(reverse("care:request_detail", args=[self.draft.pk])).content.decode()
        data = self.client.get(reverse("care:candidates_json", args=[self.draft.pk])).json()
        self.assertNotIn("Hiddenperson", page)
        self.assertNotIn(hidden.pk, [c["id"] for c in data["candidates"]])

    def test_other_users_cannot_open_a_request(self):
        req = services.send_request(self.draft, self.parent, self.caregiver.pk)
        url = reverse("care:request_detail", args=[req.pk])
        for outsider in (self.make_parent(), self.make_caregiver(), self.make_coordinator()):
            self.login(outsider)
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.post(reverse("care:request_action", args=[req.pk]), {"action": "cancel"}).status_code, 404)
            self.assertIn(self.client.get(reverse("care:candidates_json", args=[req.pk])).status_code, (403, 404))
        req.refresh_from_db()
        self.assertEqual(req.status, CareRequest.Status.SENT)

    def test_caregiver_cannot_see_a_draft_or_browse_requests(self):
        self.login(self.caregiver)
        self.assertEqual(self.client.get(reverse("care:request_detail", args=[self.draft.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("care:candidates_json", args=[self.draft.pk])).status_code, 403)
        self.assertEqual(list(self.client.get(reverse("care:request_list")).context["requests"]), [])

    def test_caregiver_sees_only_minimal_parent_and_request_details(self):
        req = services.send_request(self.draft, self.parent, self.caregiver.pk)
        page = self.login(self.caregiver).get(reverse("care:request_detail", args=[req.pk])).content.decode()
        self.assertIn(self.parent.public_name, page)
        self.assertIn(req.area.name, page)
        for secret in self.private_strings(self.parent):
            self.assertNotIn(secret, page)

    def test_parents_cannot_browse_caregivers_without_a_request_and_there_are_no_child_pages(self):
        self.login(self.parent)
        for url in ("/ops/caregivers/", f"/ops/caregivers/{self.caregiver.caregiver_profile.pk}/", "/ops/users/"):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get("/children/").status_code, 404)

    def test_messages_are_limited_to_the_two_participants(self):
        req = services.respond(services.send_request(self.draft, self.parent, self.caregiver.pk), self.caregiver, accept=True)
        services.post_message(req, self.parent, "synthetic-private-note")
        with self.assertRaises(PilotError):
            services.post_message(req, self.make_parent(), "intruder")
        self.assertContains(self.login(self.caregiver).get(reverse("care:request_detail", args=[req.pk])), "synthetic-private-note")
        admin_page = self.login(self.make_admin()).get(reverse("care:request_detail", args=[req.pk]))
        self.assertNotContains(admin_page, "synthetic-private-note")

    def test_coordinator_view_has_names_and_status_only(self):
        page = self.login(self.make_coordinator()).get(reverse("pilot:coordinator")).content.decode()
        self.assertIn(self.caregiver.public_name, page)
        for user in (self.parent, self.caregiver):
            for secret in self.private_strings(user):
                self.assertNotIn(secret, page)

    def test_user_string_and_audit_metadata_do_not_leak_identity(self):
        self.assertNotIn("@", str(self.parent))
        services.send_request(self.draft, self.parent, self.caregiver.pk)
        from pilot.models import AuditEvent

        blob = " ".join(str(e.metadata) for e in AuditEvent.objects.all())
        for secret in self.private_strings(self.parent) + self.private_strings(self.caregiver):
            self.assertNotIn(secret, blob)


class ConsentAndDeletionTests(PilotTestCase):
    def test_consent_is_recorded_with_version_scope_and_time_and_can_be_withdrawn(self):
        parent = self.make_parent(ready=False)
        self.login(parent)
        self.client.post(reverse("accounts:consent"), {"action": "grant"})  # box not ticked
        self.assertFalse(has_active_consent(parent))
        self.client.post(reverse("accounts:consent"), {"action": "grant", "agree": "on"})
        record = ConsentRecord.objects.get(user=parent)
        self.assertEqual((record.version, record.scope), (self.version, "pilot_participation"))
        self.assertIsNotNone(record.granted_at)
        self.client.post(reverse("accounts:consent"), {"action": "withdraw"})
        record.refresh_from_db()
        self.assertIsNotNone(record.withdrawn_at)  # history kept, not deleted
        self.assertFalse(has_active_consent(parent))

    def test_withdrawing_consent_removes_caregiver_from_discovery_and_cancels_requests(self):
        parent, caregiver = self.make_parent(), self.make_caregiver()
        req = services.send_request(self.make_draft(parent), parent, caregiver.pk)
        self.login(caregiver).post(reverse("accounts:consent"), {"action": "withdraw"})
        req.refresh_from_db()
        self.assertEqual(req.status, CareRequest.Status.CANCELLED)
        self.assertEqual(services.candidates_for_request(self.make_draft(parent)), [])

    def test_new_consent_version_requires_everyone_to_agree_again(self):
        parent, admin = self.make_parent(), self.make_admin()
        self.make_caregiver()
        self.login(admin).post(reverse("ops:config_update"), {"request_expiry_minutes": 60, "retention_days": 90, "consent_version": "pilot-v3"})
        self.assertFalse(has_active_consent(parent))
        self.assertIsNotNone(services.participant_block_reason(parent))

    def test_account_deletion_erases_personal_data(self):
        parent, caregiver = self.make_parent(), self.make_caregiver()
        req = services.respond(services.send_request(self.make_draft(parent), parent, caregiver.pk), caregiver, accept=True)
        services.post_message(req, caregiver, "hello from caregiver")
        old_email, pk = caregiver.email, caregiver.pk
        self.login(caregiver)
        self.client.post(reverse("accounts:delete_account"), {"password": "wrong-password-1"})
        self.assertTrue(User.objects.get(pk=pk).is_active)
        self.client.post(reverse("accounts:delete_account"), {"password": PASSWORD})
        gone = User.objects.get(pk=pk)
        self.assertFalse(gone.is_active)
        self.assertEqual((gone.first_name, gone.last_name, gone.phone), ("", "", ""))
        self.assertNotEqual(gone.email, old_email)
        self.assertFalse(gone.has_usable_password())
        self.assertFalse(hasattr(User.objects.get(pk=pk), "caregiver_profile"))
        self.assertEqual(AvailabilityWindow.objects.filter(caregiver=gone).count(), 0)
        req.refresh_from_db()
        self.assertEqual(req.status, CareRequest.Status.CANCELLED)
        self.assertEqual(req.messages.get().body, "")
        self.assertEqual(self.client.get(reverse("care:request_list")).status_code, 302)  # signed out
        self.assertFalse(self.client.login(username=old_email, password=PASSWORD))

    def test_retention_purge_command(self):
        from datetime import timedelta

        from django.core.management import call_command
        from django.utils import timezone

        parent, caregiver = self.make_parent(), self.make_caregiver()
        old = services.cancel(services.send_request(self.make_draft(parent), parent, caregiver.pk), parent)
        recent = services.cancel(self.make_draft(parent), parent)
        CareRequest.objects.filter(pk=old.pk).update(closed_at=timezone.now() - timedelta(days=400))
        call_command("purge_old_data", "--dry-run", verbosity=0, stdout=io.StringIO())
        self.assertEqual(CareRequest.objects.count(), 2)
        call_command("purge_old_data", verbosity=0, stdout=io.StringIO())
        self.assertEqual(list(CareRequest.objects.values_list("pk", flat=True)), [recent.pk])
