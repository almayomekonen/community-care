from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from care import services
from care.models import CareRequest, RequestStatusHistory
from pilot.models import AuditEvent, FeatureFlag, PilotConfiguration
from pilot.services import PilotError, set_flag, set_kill_switch

from .base import PilotTestCase, tomorrow

S = CareRequest.Status


class RequestLifecycleTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.parent, self.caregiver = self.make_parent(), self.make_caregiver()

    def sent(self):
        return services.send_request(self.make_draft(self.parent), self.parent, self.caregiver.pk)

    def test_happy_path_records_history_timestamps_and_audit(self):
        req = self.make_draft(self.parent)
        self.assertEqual(req.status, S.DRAFT)
        req = services.send_request(req, self.parent, self.caregiver.pk)
        self.assertEqual((req.status, req.caregiver), (S.SENT, self.caregiver))
        self.assertIsNotNone(req.sent_at)
        req = services.respond(req, self.caregiver, accept=True)
        self.assertEqual(req.status, S.ACCEPTED)
        self.assertIsNotNone(req.responded_at)
        req = services.complete_dry_run(req, self.parent)
        self.assertEqual(req.status, S.DRY_RUN_COMPLETED)
        self.assertIsNotNone(req.closed_at)
        self.assertEqual(list(req.history.values_list("to_status", flat=True)), [S.DRAFT, S.SENT, S.ACCEPTED, S.DRY_RUN_COMPLETED])
        self.assertEqual(AuditEvent.objects.filter(action="request.status_changed", target_id=str(req.pk)).count(), 3)

    def test_nothing_is_ever_accepted_automatically(self):
        req = self.sent()
        services.expire_due()
        self.client.get(reverse("care:request_list"))
        req.refresh_from_db()
        self.assertEqual(req.status, S.SENT)
        self.assertIsNone(req.responded_at)

    def test_only_the_addressed_caregiver_can_respond(self):
        req = self.sent()
        other = self.make_caregiver()
        for actor in (other, self.parent, self.make_admin()):
            with self.assertRaises(PilotError):
                services.respond(req, actor, accept=True)
        req.refresh_from_db()
        self.assertEqual(req.status, S.SENT)

    def test_decline_closes_the_request(self):
        req = services.respond(self.sent(), self.caregiver, accept=False)
        self.assertEqual(req.status, S.DECLINED)
        with self.assertRaises(PilotError):
            services.respond(req, self.caregiver, accept=True)

    def test_illegal_transitions_are_rejected(self):
        draft = self.make_draft(self.parent)
        with self.assertRaises(PilotError):
            services.complete_dry_run(draft, self.parent)  # cannot complete an unsent request
        req = self.sent()
        with self.assertRaises(PilotError):
            services.complete_dry_run(req, self.parent)  # cannot complete before acceptance
        done = services.complete_dry_run(services.respond(req, self.caregiver, accept=True), self.parent)
        for action in (lambda: services.cancel(done, self.parent), lambda: services.respond(done, self.caregiver, True)):
            with self.assertRaises(PilotError):
                action()
        for status, targets in services.TRANSITIONS.items():
            if status in services.CLOSED:
                self.assertEqual(targets, set())

    def test_cancellation_rules(self):
        draft = self.make_draft(self.parent)
        self.assertEqual(services.cancel(draft, self.parent).status, S.CANCELLED)
        req = self.sent()
        with self.assertRaises(PilotError):
            services.cancel(req, self.caregiver)  # a caregiver declines a sent request; cancelling is for accepted ones
        with self.assertRaises(PilotError):
            services.cancel(req, self.make_parent())  # a different parent
        accepted = services.respond(req, self.caregiver, accept=True)
        self.assertEqual(services.cancel(accepted, self.caregiver).status, S.CANCELLED)
        self.assertEqual(services.cancel(self.sent(), self.make_admin()).status, S.CANCELLED)

    def test_expiry_by_job_and_lazily_on_late_response(self):
        req = self.sent()
        self.assertLessEqual(req.expires_at, req.start)
        self.assertEqual(services.expire_due(now=req.expires_at - timedelta(seconds=1)), 0)
        self.assertEqual(services.expire_due(now=req.expires_at), 1)
        req.refresh_from_db()
        self.assertEqual(req.status, S.EXPIRED)
        self.assertIsNone(req.history.last().actor)

        late = self.sent()
        CareRequest.objects.filter(pk=late.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        with self.assertRaises(PilotError):
            services.respond(late, self.caregiver, accept=True)
        late.refresh_from_db()
        self.assertEqual(late.status, S.EXPIRED)

    def test_expiry_deadline_uses_configuration_and_never_passes_window_start(self):
        config = PilotConfiguration.load()
        config.request_expiry_minutes = 30
        config.save()
        req = self.sent()
        self.assertAlmostEqual((req.expires_at - req.sent_at).total_seconds(), 1800, delta=5)
        config.request_expiry_minutes = 60 * 24 * 7
        config.save()
        services.cancel(req, self.parent)
        self.assertEqual(self.sent().expires_at, tomorrow(8))

    def test_cannot_send_to_someone_who_is_not_currently_eligible(self):
        hidden = self.make_caregiver(status="submitted")
        req = self.make_draft(self.parent)
        with self.assertRaises(PilotError):
            services.send_request(req, self.parent, hidden.pk)
        with self.assertRaises(PilotError):
            services.send_request(req, self.make_parent(), self.caregiver.pk)  # not the owner
        req.refresh_from_db()
        self.assertEqual((req.status, req.caregiver), (S.DRAFT, None))

    def test_caregiver_cannot_accept_two_overlapping_requests(self):
        first = self.sent()
        other_parent = self.make_parent()
        second = services.send_request(self.make_draft(other_parent), other_parent, self.caregiver.pk)
        services.respond(first, self.caregiver, accept=True)
        with self.assertRaises(PilotError):
            services.respond(second, self.caregiver, accept=True)

    def test_views_drive_the_same_state_machine(self):
        req = self.make_draft(self.parent)
        url = reverse("care:request_action", args=[req.pk])
        self.login(self.parent).post(url, {"action": "send", "caregiver": self.caregiver.pk})
        self.login(self.caregiver).post(url, {"action": "accept"})
        self.client.post(url, {"action": "proceed"})  # the caregiver cannot decide for the parent
        req.refresh_from_db()
        self.assertEqual(req.status, S.ACCEPTED)
        self.login(self.parent).post(url, {"action": "proceed"})
        req.refresh_from_db()
        self.assertEqual(req.status, S.DRY_RUN_COMPLETED)
        self.assertEqual(RequestStatusHistory.objects.filter(request=req).count(), 4)


class DryRunOnlyGateTests(PilotTestCase):
    def test_real_handover_is_disabled_and_not_configurable(self):
        self.assertIs(settings.REAL_HANDOVER_ENABLED, False)
        source = (settings.BASE_DIR / "config" / "settings.py").read_text(encoding="utf-8")
        self.assertIn("REAL_HANDOVER_ENABLED = False", source)
        self.assertNotIn('env_bool("REAL_HANDOVER', source)

    def test_database_refuses_any_mode_other_than_dry_run(self):
        req = self.make_draft(self.make_parent())
        self.assertEqual([c[0] for c in CareRequest.Mode.choices], ["dry_run"])
        with self.assertRaises(IntegrityError), transaction.atomic():
            CareRequest.objects.filter(pk=req.pk).update(mode="real")


class FlagsAndKillSwitchTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.parent, self.caregiver, self.admin = self.make_parent(), self.make_caregiver(), self.make_admin()

    def test_kill_switch_blocks_discovery_new_requests_sending_and_accepting(self):
        draft = self.make_draft(self.parent)
        sent = services.send_request(self.make_draft(self.parent, start=tomorrow(14)), self.parent, self.caregiver.pk)
        self.login(self.admin).post(reverse("ops:kill_switch"), {"active": "1", "reason": "drill"})
        self.assertTrue(PilotConfiguration.load().kill_switch_active)
        for blocked in (
            lambda: services.candidates_for_request(draft), lambda: self.make_draft(self.parent, start=tomorrow(16)),
            lambda: services.send_request(draft, self.parent, self.caregiver.pk), lambda: services.respond(sent, self.caregiver, accept=True),
        ):
            with self.assertRaises(PilotError):
                blocked()
        self.assertEqual(self.login(self.parent).get(reverse("care:candidates_json", args=[draft.pk])).status_code, 403)
        self.assertContains(self.client.get(reverse("home")), "strip-kill")
        services.respond(sent, self.caregiver, accept=False)  # declining and cancelling stay possible
        services.cancel(draft, self.parent)
        self.assertTrue(AuditEvent.objects.filter(action="kill_switch.on", actor=self.admin).exists())
        self.login(self.admin).post(reverse("ops:kill_switch"), {"active": "0"})
        self.assertEqual(len(services.candidates_for_request(self.make_draft(self.parent, start=tomorrow(16)))), 1)

    def test_discovery_flag_off_blocks_search_but_not_other_pages(self):
        draft = self.make_draft(self.parent)
        self.login(self.admin).post(reverse("ops:flag_set"), {"key": FeatureFlag.Key.DISCOVERY, "enabled": "0"})
        with self.assertRaises(PilotError):
            services.candidates_for_request(draft)
        response = self.login(self.parent).get(reverse("care:request_detail", args=[draft.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["candidates"], [])
        self.assertTrue(response.context["discovery_error"])

    def test_dry_run_flag_off_blocks_new_requests(self):
        set_flag(self.admin, FeatureFlag.Key.DRY_RUN, False)
        with self.assertRaises(PilotError):
            self.make_draft(self.parent)
        response = self.login(self.parent).post(reverse("care:request_new"), {})
        self.assertEqual(CareRequest.objects.count(), 0)
        self.assertEqual(response.status_code, 200)

    def test_unknown_flag_is_rejected_and_defaults_are_safe(self):
        with self.assertRaises(PilotError):
            set_flag(self.admin, "real_handover", True)
        self.assertFalse(FeatureFlag.DEFAULTS["document_upload"])
        set_kill_switch(self.admin, True)
        set_kill_switch(self.admin, False)
        self.assertEqual(AuditEvent.objects.filter(action__startswith="kill_switch").count(), 2)
