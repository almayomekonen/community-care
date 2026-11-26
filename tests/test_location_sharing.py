"""Temporary, consent-based location sharing: consent, permissions, expiry, revocation, access control, precision."""

from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from care import location, services
from care.models import CareRequest, LocationShare
from pilot.models import AuditEvent, FeatureFlag
from pilot.services import PilotError, set_flag, set_kill_switch

from .base import PilotTestCase

RAW_LAT, RAW_LNG = 32.0712345, 34.7798765  # what a phone might report
S = LocationShare.Status


class LocationShareTestCase(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.parent, self.caregiver, self.admin = self.make_parent(), self.make_caregiver(), self.make_admin()
        self.other_parent, self.other_caregiver = self.make_parent(), self.make_caregiver()
        self.req = services.respond(services.send_request(self.make_draft(self.parent), self.parent, self.caregiver.pk), self.caregiver, accept=True)
        FeatureFlag.objects.create(key=FeatureFlag.Key.LOCATION_SHARING, enabled=True)

    def share_url(self, share):
        return reverse("care:location_share", args=[share.public_id])

    def consented_share(self):
        share = location.invite(self.req, self.parent)
        self.login(self.caregiver).post(self.share_url(share), {"action": "position", "agree": "on", "lat": RAW_LAT, "lng": RAW_LNG, "accuracy": "35.4"})
        share.refresh_from_db()
        return share


class FlagAndScopeTests(LocationShareTestCase):
    def test_off_by_default_until_the_pilot_turns_it_on(self):
        FeatureFlag.objects.all().delete()
        self.assertFalse(FeatureFlag.DEFAULTS["location_sharing"])
        with self.assertRaises(PilotError):
            location.invite(self.req, self.parent)
        self.assertNotContains(self.login(self.parent).get(reverse("care:request_detail", args=[self.req.pk])), 'id="location"')

    def test_only_within_an_accepted_request_that_has_not_ended(self):
        sent = services.send_request(self.make_draft(self.other_parent, start=self.req.end + timedelta(hours=1)), self.other_parent, self.other_caregiver.pk)
        with self.assertRaises(PilotError):
            location.invite(sent, self.other_parent)  # not accepted yet
        CareRequest.objects.filter(pk=self.req.pk).update(end=timezone.now() - timedelta(minutes=1), start=timezone.now() - timedelta(hours=1))
        self.req.refresh_from_db()
        with self.assertRaises(PilotError):
            location.invite(self.req, self.parent)  # window over

    def test_either_participant_may_ask_only_the_other_one(self):
        share = location.invite(self.req, self.parent)
        self.assertEqual((share.sharer, share.requested_by), (self.caregiver, self.parent))
        reverse_share = location.invite(self.req, self.caregiver)
        self.assertEqual(reverse_share.sharer, self.parent)
        self.assertEqual(location.invite(self.req, self.parent), share)  # asking again reuses the open link
        for outsider in (self.other_parent, self.other_caregiver, self.admin):
            with self.assertRaises(PilotError):
                location.invite(self.req, outsider)

    def test_outsiders_cannot_create_a_share_through_the_page(self):
        for outsider in (self.other_parent, self.other_caregiver):
            response = self.login(outsider).post(reverse("care:location_invite", args=[self.req.pk]))
            self.assertEqual(response.status_code, 404)
        self.assertFalse(LocationShare.objects.exists())

    def test_expiry_is_short_and_never_after_the_request_ends(self):
        share = location.invite(self.req, self.parent)
        self.assertLessEqual(share.expires_at, timezone.now() + timedelta(minutes=settings.LOCATION_SHARE_MINUTES, seconds=5))
        start = timezone.now() + timedelta(minutes=5)
        self.other_caregiver.availability.create(start=start, end=start + timedelta(hours=1))
        short = services.respond(
            services.send_request(self.make_draft(self.other_parent, start=start, end=start + timedelta(minutes=20)), self.other_parent, self.other_caregiver.pk),
            self.other_caregiver, accept=True,
        )
        self.assertEqual(location.invite(short, self.other_parent).expires_at, short.end)


class ConsentTests(LocationShareTestCase):
    def test_nothing_is_stored_without_the_explicit_agreement(self):
        share = location.invite(self.req, self.parent)
        self.login(self.caregiver).post(self.share_url(share), {"action": "position", "lat": RAW_LAT, "lng": RAW_LNG})
        share.refresh_from_db()
        self.assertEqual((share.status, share.lat, share.consented_at), (S.PENDING, None, None))
        with self.assertRaises(PilotError):
            location.record_position(share, self.caregiver, RAW_LAT, RAW_LNG, 10)  # the service refuses too

    def test_agreement_then_one_position_per_tap(self):
        share = self.consented_share()
        self.assertEqual(share.status, S.ACTIVE)
        self.assertIsNotNone(share.consented_at)
        self.assertEqual((share.lat, share.lng, share.accuracy_m), (32.071, 34.78, 35))
        self.assertTrue(AuditEvent.objects.filter(action="location.share_consented").exists())

    def test_the_page_explains_and_does_not_claim_phone_number_lookup(self):
        share = location.invite(self.req, self.parent)
        page = self.login(self.caregiver).get(self.share_url(share))
        self.assertContains(page, "זה לא מעקב")
        self.assertContains(page, "כל לחיצה שולחת מיקום אחד, פעם אחת")
        self.assertContains(page, "עלול לחשוף את הבית שלכם או כתובת קרובה")  # the warning, before agreeing
        self.assertContains(page, "הבנתי שהמיקום עלול לחשוף את הבית שלי")  # and in the agreement itself
        self.assertContains(page, "אי אפשר לאתר אדם לפי מספר טלפון")
        self.assertContains(page, 'name="agree"')
        self.assertContains(page, 'value="area"')  # manual neighbourhood fallback is always offered

    def test_manual_neighbourhood_when_the_browser_cannot_give_a_position(self):
        share = location.invite(self.req, self.parent)
        self.login(self.caregiver).post(self.share_url(share), {"action": "area", "agree": "on", "area": self.near.pk})
        share.refresh_from_db()
        self.assertEqual((share.status, share.manual_area, share.lat), (S.ACTIVE, self.near, None))
        page = self.login(self.parent).get(reverse("care:request_detail", args=[self.req.pk]))
        self.assertContains(page, "נבחר ידנית")
        self.assertContains(page, self.near.name)
        self.login(self.caregiver).post(self.share_url(share), {"action": "area", "area": "99999"})
        share.refresh_from_db()
        self.assertEqual(share.manual_area, self.near)  # unknown area refused, previous value kept

    def test_invalid_positions_are_refused(self):
        share = self.consented_share()
        for lat, lng, acc in ((200, 34.7, 10), ("nan", 34.7, 10), (32.1, "x", 10), (32.1, 34.7, -5), (32.1, 34.7, 10**7)):
            with self.assertRaises(PilotError):
                location.record_position(share, self.caregiver, lat, lng, acc)
        share.refresh_from_db()
        self.assertEqual((share.lat, share.lng), (32.071, 34.78))


class AccessControlTests(LocationShareTestCase):
    def test_only_the_invited_person_can_open_the_link(self):
        share = location.invite(self.req, self.parent)
        self.assertEqual(self.login(self.caregiver).get(self.share_url(share)).status_code, 200)
        for other in (self.parent, self.other_parent, self.other_caregiver, self.admin):
            self.assertEqual(self.login(other).get(self.share_url(share)).status_code, 404, other)
            self.login(other).post(self.share_url(share), {"action": "position", "agree": "on", "lat": 1, "lng": 1})
        share.refresh_from_db()
        self.assertEqual(share.status, S.PENDING)

    def test_signed_out_visitors_are_sent_to_sign_in_and_back(self):
        share = location.invite(self.req, self.parent)
        self.client.logout()
        response = self.client.get(self.share_url(share))
        self.assertEqual(response.status_code, 302)
        self.assertIn("next=" + self.share_url(share), response["Location"])

    def test_only_the_person_who_asked_sees_the_position(self):
        self.consented_share()
        detail = reverse("care:request_detail", args=[self.req.pk])
        self.assertContains(self.login(self.parent).get(detail), "mlat=32.071&amp;mlon=34.78")
        for other in (self.caregiver, self.admin):
            page = self.login(other).get(detail)
            self.assertNotContains(page, "32.071")
            self.assertNotContains(page, "mlat=")
        for outsider in (self.other_parent, self.other_caregiver):
            self.assertEqual(self.login(outsider).get(detail).status_code, 404)
        share = LocationShare.objects.get()
        self.assertIsNone(location.view_for_requester(share, self.admin))
        self.assertIsNone(location.view_for_requester(share, self.caregiver))

    def test_outsiders_cannot_stop_someone_elses_share(self):
        share = self.consented_share()
        for outsider in (self.other_parent, self.admin):
            self.assertEqual(self.login(outsider).post(reverse("care:location_stop", args=[share.public_id])).status_code, 404)
        share.refresh_from_db()
        self.assertEqual(share.status, S.ACTIVE)


class PrecisionTests(LocationShareTestCase):
    def test_live_position_is_rounded_and_the_raw_value_is_never_stored_or_shown(self):
        share = self.consented_share()
        self.assertEqual(settings.LOCATION_SHARE_DECIMALS, 3)  # about 100 m
        page = self.login(self.parent).get(reverse("care:request_detail", args=[self.req.pk])).content.decode()
        for raw in ("32.0712345", "34.7798765", "32.0712", "34.7799"):
            self.assertNotIn(raw, page)
        self.assertEqual(LocationShare.objects.filter(lat=RAW_LAT).count(), 0)
        for event in AuditEvent.objects.filter(action__startswith="location."):
            self.assertNotIn("lat", event.metadata)
            self.assertNotIn("32.07", str(event.metadata))
        self.assertEqual(share.lat, 32.071)

    def test_matching_keeps_its_own_coarser_origin_and_ignores_live_sharing(self):
        self.consented_share()
        self.req.refresh_from_db()
        self.assertIsNone(self.req.origin_lat)  # live position never becomes a search origin
        self.assertEqual(services.request_origin(self.req).lat, self.center.lat)

    def test_sharing_code_asks_once_per_tap_and_never_tracks(self):
        script = (settings.BASE_DIR / "static" / "js" / "share.js").read_text(encoding="utf-8")
        self.assertEqual(script.count("getCurrentPosition("), 1)
        self.assertIn('btn.addEventListener("click"', script)
        for tracking in ("watchPosition", "setInterval", "setTimeout", "sendBeacon", "visibilitychange"):
            self.assertNotIn(tracking, script)


class ExpiryRevocationRetentionTests(LocationShareTestCase):
    def assertWiped(self, share, status):
        share.refresh_from_db()
        self.assertEqual(share.status, status)
        self.assertEqual((share.lat, share.lng, share.accuracy_m, share.manual_area, share.position_at), (None, None, None, None, None))
        self.assertIsNotNone(share.closed_at)

    def test_expiry_deletes_the_position_and_closes_the_link(self):
        share = self.consented_share()
        LocationShare.objects.filter(pk=share.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        services.expire_due()
        self.assertWiped(share, S.EXPIRED)
        page = self.login(self.caregiver).get(self.share_url(share))
        self.assertContains(page, "שיתוף המיקום הזה הסתיים")
        with self.assertRaises(PilotError):
            location.record_position(share, self.caregiver, RAW_LAT, RAW_LNG, 10)

    def test_expiry_is_applied_on_read_even_without_the_scheduled_job(self):
        share = self.consented_share()
        LocationShare.objects.filter(pk=share.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        share.refresh_from_db()
        self.assertIsNone(location.view_for_requester(share, self.parent))
        self.assertWiped(share, S.EXPIRED)

    def test_the_sharer_can_stop_at_any_time(self):
        share = self.consented_share()
        self.login(self.caregiver).post(self.share_url(share), {"action": "stop"})
        self.assertWiped(share, S.STOPPED)
        self.assertEqual(share.close_reason, "stopped_by_sharer")

    def test_the_person_who_asked_can_stop_too(self):
        share = self.consented_share()
        self.login(self.parent).post(reverse("care:location_stop", args=[share.public_id]))
        self.assertWiped(share, S.STOPPED)
        self.assertEqual(share.close_reason, "stopped_by_requester")

    def test_closing_the_request_ends_sharing(self):
        share = self.consented_share()
        services.cancel(self.req, self.parent)
        self.assertWiped(share, S.EXPIRED)
        self.assertEqual(share.close_reason, "request_cancelled")

    def test_suspension_or_consent_withdrawal_ends_sharing(self):
        share = self.consented_share()
        services.cancel_open_requests_for(self.caregiver, actor=self.admin, note="suspended")
        self.assertWiped(share, S.EXPIRED)

    def test_emergency_stop_and_turning_the_flag_off_end_sharing(self):
        share = self.consented_share()
        set_kill_switch(self.admin, True, "drill")
        self.assertIsNone(location.view_for_requester(share, self.parent))
        self.assertWiped(share, S.STOPPED)
        set_kill_switch(self.admin, False)
        second = self.consented_share()
        set_flag(self.admin, FeatureFlag.Key.LOCATION_SHARING, False)
        services.expire_due()
        self.assertWiped(second, S.STOPPED)

    def test_a_closed_share_can_never_hold_a_position(self):
        share = self.consented_share()
        location.stop(share, self.caregiver)
        with self.assertRaises(IntegrityError), transaction.atomic():
            LocationShare.objects.filter(pk=share.pk).update(lat=32.0, lng=34.0)

    def test_share_records_are_deleted_with_their_request_by_retention(self):
        share = self.consented_share()
        services.cancel(self.req, self.parent)
        CareRequest.objects.filter(pk=self.req.pk).update(closed_at=timezone.now() - timedelta(days=400))
        from django.core.management import call_command

        call_command("purge_old_data", stdout=__import__("io").StringIO())
        self.assertFalse(LocationShare.objects.filter(pk=share.pk).exists())
