"""Every way a location share ends must cut off access at once, and precision stays within safe bounds."""

from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from care import location, services
from care.models import LocationShare
from pilot.models import FeatureFlag
from pilot.services import PilotError, set_kill_switch

from .test_location_sharing import RAW_LAT, RAW_LNG, LocationShareTestCase


class EndingsCutOffAccessImmediately(LocationShareTestCase):
    def end_by(self, how, share):
        if how == "sharer_stops":
            self.login(self.caregiver).post(self.share_url(share), {"action": "stop"})
        elif how == "requester_stops":
            self.login(self.parent).post(reverse("care:location_stop", args=[share.public_id]))
        elif how == "expiry":
            LocationShare.objects.filter(pk=share.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        elif how == "request_closed":
            services.cancel(self.req, self.parent)
        elif how == "emergency_stop":
            set_kill_switch(self.admin, True, "drill")
        elif how == "flag_off":
            FeatureFlag.objects.filter(key=FeatureFlag.Key.LOCATION_SHARING).update(enabled=False)

    def assertNoAccess(self, share, how):
        detail = reverse("care:request_detail", args=[self.req.pk])
        page = self.login(self.parent).get(detail)
        self.assertNotContains(page, "mlat=", msg_prefix=how)  # the very next page view shows nothing
        self.assertNotContains(page, "32.071", msg_prefix=how)
        share.refresh_from_db()
        self.assertIsNone(location.view_for_requester(share, self.parent), how)
        with self.assertRaises(PilotError, msg=how):
            location.record_position(share, self.caregiver, RAW_LAT, RAW_LNG, 10)
        self.login(self.caregiver).post(self.share_url(share), {"action": "position", "agree": "on", "lat": RAW_LAT, "lng": RAW_LNG})
        share.refresh_from_db()
        self.assertFalse(share.is_open, how)
        self.assertEqual((share.lat, share.lng, share.manual_area_id, share.position_at), (None, None, None, None), how)
        self.assertContains(self.login(self.caregiver).get(self.share_url(share)), "שיתוף המיקום הזה הסתיים", msg_prefix=how)

    def check(self, how):
        share = self.consented_share()
        self.assertEqual(share.lat, 32.071)
        self.end_by(how, share)
        self.assertNoAccess(share, how)

    def test_sharer_stops(self):
        self.check("sharer_stops")

    def test_requester_stops(self):
        self.check("requester_stops")

    def test_expiry(self):
        self.check("expiry")

    def test_request_closed(self):
        self.check("request_closed")

    def test_emergency_stop(self):
        self.check("emergency_stop")

    def test_flag_off(self):
        self.check("flag_off")

    def test_a_new_link_is_needed_after_an_ending(self):
        share = self.consented_share()
        location.stop(share, self.caregiver)
        fresh = location.invite(self.req, self.parent)
        self.assertNotEqual(fresh.public_id, share.public_id)
        self.assertEqual(fresh.status, LocationShare.Status.PENDING)  # consent is asked again


class PrecisionBoundsTests(LocationShareTestCase):
    def test_default_stays_three_decimals_until_the_product_decision_is_made(self):
        self.assertEqual(location.share_decimals(), 3)
        page = self.login(self.caregiver).get(self.share_url(location.invite(self.req, self.parent)))
        self.assertContains(page, "מעוגל לכ-110 מטר")

    @override_settings(LOCATION_SHARE_DECIMALS=6)
    def test_a_misconfiguration_can_never_make_it_finer_than_about_100_m(self):
        self.assertEqual(location.round_position(RAW_LAT, RAW_LNG), (32.071, 34.78))

    @override_settings(LOCATION_SHARE_DECIMALS=2)
    def test_the_recommended_coarser_setting_rounds_to_about_1_km(self):
        self.assertEqual(location.round_position(RAW_LAT, RAW_LNG), (32.07, 34.78))
        page = self.login(self.caregiver).get(self.share_url(location.invite(self.req, self.parent)))
        self.assertContains(page, "מעוגל לכ-1100 מטר")
        self.assertContains(page, 'data-decimals="2"')  # the browser rounds the same way before sending

    @override_settings(LOCATION_SHARE_DECIMALS=0)
    def test_never_coarser_than_two_decimals_either(self):
        self.assertEqual(location.share_decimals(), 2)
