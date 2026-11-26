from unittest import mock

from django.core import mail
from django.test import override_settings
from django.urls import reverse

from care import services
from care.models import VideoMeeting
from integrations import maps, video
from integrations.http import ProviderError, request_json
from integrations.notifications import notify
from pilot.models import FeatureFlag
from pilot.services import PilotError, set_flag

from .base import PilotTestCase

BROWSER_KEY, SERVER_KEY, ZOOM_SECRET = "browser-key-PLACEHOLDER", "server-key-PLACEHOLDER", "zoom-secret-PLACEHOLDER"
ZOOM = {"VIDEO_PROVIDER": "zoom", "ZOOM_ACCOUNT_ID": "acct", "ZOOM_CLIENT_ID": "cid", "ZOOM_CLIENT_SECRET": ZOOM_SECRET, "ZOOM_HOST_USER": "host@test.invalid"}


class MapFallbackTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.parent, self.caregiver = self.make_parent(), self.make_caregiver()
        self.draft = self.make_draft(self.parent)
        self.url = reverse("care:request_detail", args=[self.draft.pk])

    def test_without_a_provider_the_list_works_and_no_map_code_is_loaded(self):
        response = self.login(self.parent).get(self.url)
        self.assertEqual(response.context["map_config"], {"provider": "none"})
        self.assertContains(response, 'class="card candidate"')
        self.assertContains(response, 'id="list-panel"')
        self.assertNotContains(response, "map.js")
        self.assertNotContains(response, 'id="map"')

    @override_settings(DEBUG=True)
    def test_development_notice_when_maps_are_not_configured(self):
        self.assertContains(self.login(self.parent).get(self.url), "MAPS_PROVIDER")

    @override_settings(MAPS_PROVIDER="google")
    def test_google_selected_without_key_falls_back_and_reports_the_problem(self):
        self.assertEqual(maps.get_maps_provider().name, "none")
        self.assertIn("GOOGLE_MAPS_BROWSER_KEY", maps.maps_status()["problem"])
        self.assertNotContains(self.login(self.parent).get(self.url), "map.js")
        self.assertContains(self.login(self.make_admin()).get(reverse("ops:dashboard")), "GOOGLE_MAPS_BROWSER_KEY")

    @override_settings(MAPS_PROVIDER="google", GOOGLE_MAPS_BROWSER_KEY=BROWSER_KEY, GOOGLE_MAPS_SERVER_KEY=SERVER_KEY)
    def test_google_configured_sends_only_the_browser_key_to_the_page(self):
        response = self.login(self.parent).get(self.url)
        self.assertContains(response, "map.js")
        self.assertContains(response, BROWSER_KEY)
        self.assertNotContains(response, SERVER_KEY)
        self.assertContains(response, 'data-view="list"')  # accessible list toggle stays available
        self.assertNotContains(self.login(self.make_admin()).get(reverse("ops:dashboard")), SERVER_KEY)

    @override_settings(MAPS_PROVIDER="osm")
    def test_map_flag_off_forces_list_even_when_a_provider_is_configured(self):
        self.assertContains(self.login(self.parent).get(self.url), "map.js")
        set_flag(self.make_admin(), FeatureFlag.Key.MAP, False)
        response = self.login(self.parent).get(self.url)
        self.assertNotContains(response, "map.js")
        self.assertContains(response, 'class="card candidate"')

    def test_no_results_state_offers_safe_next_steps(self):
        self.caregiver.caregiver_profile.unavailable_now = True
        self.caregiver.caregiver_profile.save()
        response = self.login(self.parent).get(self.url)
        self.assertEqual(response.context["candidates"], [])
        self.assertContains(response, "לא נמצאו מסייעים מתאימים")

    def test_bad_bbox_is_rejected(self):
        self.login(self.parent)
        url = reverse("care:candidates_json", args=[self.draft.pk])
        for bad in ("1,2,3", "a,b,c,d", "999,0,0,0"):
            self.assertEqual(self.client.get(url, {"bbox": bad}).status_code, 400)

    def test_no_route_or_eta_capability_is_claimed(self):
        for provider in (maps.MapsProvider(), maps.OsmMapsProvider(), maps.GoogleMapsProvider("k", "s")):
            self.assertFalse(provider.supports_routes)
        page = self.login(self.parent).get(self.url).content.decode()
        self.assertIn("קו אווירי", page)
        for claim in ("זמן הגעה", "תנועה", "ETA"):
            self.assertNotIn(claim, page)

    def test_geocoding_snaps_results_and_fails_safely(self):
        provider = maps.GoogleMapsProvider(BROWSER_KEY, SERVER_KEY)
        ok = {"status": "OK", "results": [{"geometry": {"location": {"lat": 32.071234, "lng": 34.774321}}}]}
        with mock.patch("integrations.maps.request_json", return_value=ok) as call:
            self.assertEqual(provider.geocode("some street 5"), maps.GeoPoint(32.07, 34.77))
            self.assertTrue(call.call_args.args[1].startswith("https://maps.googleapis.com/"))
        with mock.patch("integrations.maps.request_json", return_value={"status": "ZERO_RESULTS"}):
            self.assertIsNone(provider.geocode("nowhere"))
        with mock.patch("integrations.maps.request_json", return_value={"status": "REQUEST_DENIED"}), self.assertRaises(ProviderError):
            provider.geocode("x")
        with self.assertRaises(ProviderError):
            maps.MapsProvider().geocode("x")
        with self.assertRaises(ProviderError):
            request_json("GET", "http://insecure.example/")

    @override_settings(MAPS_PROVIDER="google", GOOGLE_MAPS_BROWSER_KEY=BROWSER_KEY, GOOGLE_MAPS_SERVER_KEY=SERVER_KEY)
    def test_address_search_picks_nearest_area_and_survives_provider_errors(self):
        from datetime import timedelta

        from care.models import CareRequest

        from .base import tomorrow

        start = tomorrow(13)
        data = {"group": self.group.pk, "radius_km": 3, "start": start.strftime("%Y-%m-%dT%H:%M"), "end": (start + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"),
                "children_count": 1, "age_bands": ["3-6"], "place": "synthetic street 1"}
        self.login(self.parent)
        with mock.patch("integrations.maps.request_json", side_effect=ProviderError("down")):
            response = self.client.post(reverse("care:request_new"), data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(CareRequest.objects.count(), 1)
        near = {"status": "OK", "results": [{"geometry": {"location": {"lat": self.near.lat, "lng": self.near.lng}}}]}
        with mock.patch("integrations.maps.request_json", return_value=near):
            self.client.post(reverse("care:request_new"), data)
        created = CareRequest.objects.latest("pk")
        self.assertEqual(created.area, self.near)
        self.assertNotIn("synthetic street", created.requirements)


class VideoTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.parent, self.caregiver, self.admin = self.make_parent(), self.make_caregiver(), self.make_admin()
        self.req = services.respond(services.send_request(self.make_draft(self.parent), self.parent, self.caregiver.pk), self.caregiver, accept=True)

    def test_zoom_selected_without_credentials_falls_back_to_manual_and_never_fabricates(self):
        with override_settings(VIDEO_PROVIDER="zoom"):
            self.assertEqual(video.get_video_provider().name, "manual")
            self.assertIn("ZOOM_CLIENT_SECRET", video.video_status()["problem"])
            with self.assertRaises(PilotError):
                services.create_video_meeting(self.req, self.parent)
        self.assertEqual(VideoMeeting.objects.count(), 0)
        self.assertNotContains(self.login(self.parent).get(reverse("care:request_detail", args=[self.req.pk])), "zoom.us/j/")

    def test_manual_link_is_admin_only_and_validated(self):
        with self.assertRaises(PilotError):
            services.set_manual_meeting_link(self.req, self.parent, "https://zoom.us/j/123")
        for bad in ("http://zoom.us/j/1", "https://zoom.us.evil.example/j/1", "https://evil.example/zoom.us", "javascript:alert(1)", ""):
            with self.assertRaises(PilotError):
                services.set_manual_meeting_link(self.req, self.admin, bad)
        self.login(self.admin).post(reverse("ops:request_manual_link", args=[self.req.pk]), {"url": "https://us02web.zoom.us/j/123456"})
        self.assertEqual(VideoMeeting.objects.get().source, "manual")

    def test_join_requires_notice_consent_and_is_limited_to_participants(self):
        services.set_manual_meeting_link(self.req, self.admin, "https://zoom.us/j/123456")
        url = reverse("care:video_join", args=[self.req.pk])
        self.assertEqual(self.login(self.make_parent()).get(url).status_code, 404)
        self.login(self.caregiver)
        self.assertContains(self.client.get(url), "אינה מוקלטת")
        self.assertEqual(self.client.post(url, {}).status_code, 200)  # no consent, no redirect
        response = self.client.post(url, {"agree": "on"})
        self.assertEqual((response.status_code, response["Location"]), (302, "https://zoom.us/j/123456"))
        set_flag(self.admin, FeatureFlag.Key.VIDEO, False)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_video_only_after_acceptance(self):
        sent = services.send_request(self.make_draft(self.parent, start=self.req.end), self.parent, self.caregiver.pk)
        with self.assertRaises(PilotError):
            services.set_manual_meeting_link(sent, self.admin, "https://zoom.us/j/1")

    @override_settings(**ZOOM)
    def test_zoom_meeting_is_created_server_side_without_recording_or_leaking_secrets(self):
        responses = [{"access_token": "tok-PLACEHOLDER", "expires_in": 3599}, {"id": 987, "join_url": "https://us02web.zoom.us/j/987", "start_url": "https://zoom.us/s/987?zak=host"}]
        with mock.patch("integrations.video.request_json", side_effect=responses) as call:
            page = self.login(self.parent).get(reverse("care:request_detail", args=[self.req.pk]))
            self.assertEqual(call.call_count, 0)  # nothing is created just by viewing
            self.client.post(reverse("care:request_action", args=[self.req.pk]), {"action": "video_create"})
        token_call, create_call = call.call_args_list
        self.assertTrue(token_call.args[1].startswith("https://zoom.us/oauth/token?grant_type=account_credentials"))
        self.assertTrue(create_call.args[1].endswith("/users/host%40test.invalid/meetings"))
        self.assertNotIn("/users/me/", create_call.args[1])
        body = create_call.kwargs["body"]
        self.assertEqual(body["settings"]["auto_recording"], "none")
        self.assertEqual((body["settings"]["waiting_room"], body["settings"]["join_before_host"]), (False, True))  # the two can start without the host
        self.assertNotIn(self.parent.first_name, body["topic"])
        meeting = VideoMeeting.objects.get()
        self.assertEqual((meeting.join_url, meeting.external_id, meeting.source), ("https://us02web.zoom.us/j/987", "987", "zoom"))
        after = self.client.get(reverse("care:request_detail", args=[self.req.pk])).content.decode()
        for secret in (ZOOM_SECRET, "tok-PLACEHOLDER", "zak=host"):
            self.assertNotIn(secret, page.content.decode() + after)
        with self.assertRaises(PilotError):
            services.create_video_meeting(self.req, self.caregiver)  # one meeting per request

    @override_settings(**ZOOM)
    def test_zoom_outage_gives_a_friendly_error_and_no_meeting(self):
        with mock.patch("integrations.video.request_json", side_effect=ProviderError("HTTP 500")), self.assertRaises(PilotError):
            services.create_video_meeting(self.req, self.parent)
        self.assertEqual(VideoMeeting.objects.count(), 0)

    @override_settings(VIDEO_PROVIDER="disabled")
    def test_disabled_provider_shows_a_disabled_state(self):
        self.assertContains(self.login(self.parent).get(reverse("care:request_detail", args=[self.req.pk])), "שיחות וידאו אינן מופעלות")
        with self.assertRaises(PilotError):
            services.set_manual_meeting_link(self.req, self.admin, "https://zoom.us/j/1")


class NotificationTests(PilotTestCase):
    def test_console_provider_sends_nothing(self):
        with self.assertLogs("pilot.notifications", level="INFO"):
            notify(self.make_parent(), "subject", "body")
        self.assertEqual(mail.outbox, [])

    @override_settings(NOTIFICATION_PROVIDER="email", EMAIL_HOST="smtp.test.invalid", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_email_provider_sends_only_when_explicitly_configured(self):
        parent = self.make_parent()
        notify(parent, "subject", "body")
        self.assertEqual([m.to for m in mail.outbox], [[parent.email]])


class HebrewRtlMobileTests(PilotTestCase):
    def test_pages_are_hebrew_rtl_and_mobile_ready(self):
        pages = (
            (None, "home"), (None, "accounts:signup"), (self.make_parent(), "home"),
            (self.make_caregiver(), "care:availability"), (self.make_admin(), "ops:dashboard"),
        )
        for user, name in pages:
            if user:
                self.login(user)
            html = self.client.get(reverse(name)).content.decode()
            self.assertIn('<html lang="he" dir="rtl"', html, name)
            self.assertIn('name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"', html)
            self.assertIn("ללא העברת ילדים בפועל", html)  # the pilot/dry-run banner is on every page
            self.assertIn("noindex", html)

    def test_stylesheet_uses_direction_neutral_properties(self):
        from django.conf import settings

        css = (settings.BASE_DIR / "static" / "css" / "app.css").read_text(encoding="utf-8")
        for physical in ("margin-left", "margin-right", "padding-left", "padding-right", "text-align: left", "text-align: right", "float:"):
            self.assertNotIn(physical, css)

    def test_critical_parent_flow_through_the_real_pages(self):
        from datetime import timedelta

        from care.models import CareRequest

        from .base import tomorrow

        parent, caregiver = self.make_parent(), self.make_caregiver()
        start = tomorrow(9)
        self.login(parent)
        form_page = self.client.get(reverse("care:request_new")).content.decode()
        self.assertIn('type="datetime-local"', form_page)
        self.assertNotIn('name="place"', form_page)  # address search hidden when not configured
        response = self.client.post(reverse("care:request_new"), {
            "group": self.group.pk, "area": self.center.pk, "radius_km": 3, "start": start.strftime("%Y-%m-%dT%H:%M"),
            "end": (start + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"), "children_count": 2, "age_bands": ["3-6", "7-10"], "requirements": "",
        }, follow=True)
        self.assertContains(response, caregiver.public_name)
        self.assertContains(response, "למה מוצג/ת")
        req = CareRequest.objects.get()
        response = self.client.post(reverse("care:request_action", args=[req.pk]), {"action": "send", "caregiver": caregiver.pk}, follow=True)
        self.assertContains(response, "נשלחה")
        self.assertNotContains(response, 'value="accept"')  # the parent can never accept on the caregiver's behalf

    def test_onboarding_checklist_guides_a_new_caregiver(self):
        from accounts.models import VerificationStatus

        caregiver = self.make_caregiver(status=VerificationStatus.NOT_STARTED, ready=False, available=False, email_verified_at=None)
        response = self.login(caregiver).get(reverse("home"))
        self.assertFalse(response.context["ready"])
        self.assertEqual([s["done"] for s in response.context["steps"]], [False, False, False, True, False, False, False])
        self.assertContains(self.client.get(reverse("what_we_check")), "אינו בדיקת רקע")
