"""Location matching, real-Zoom behaviour, concern reporting and the security-review fixes for a limited pilot."""

import io
from datetime import timedelta
from unittest import mock

from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from accounts.forms import SignupForm
from accounts.models import VerificationStatus
from accounts.ratelimit import client_ip
from care import services
from care.forms import CareRequestForm
from care.models import CareRequest, VideoMeeting
from integrations.http import ProviderError
from integrations.maps import GRID_DEGREES, GeoPoint, haversine_km
from pilot.models import AuditEvent, ConcernReport, Membership, PilotGroup
from pilot.services import PilotError, set_group_active, set_membership_status

from .base import PASSWORD, PilotTestCase, tomorrow

ZOOM = {"VIDEO_PROVIDER": "zoom", "ZOOM_ACCOUNT_ID": "acct", "ZOOM_CLIENT_ID": "cid", "ZOOM_CLIENT_SECRET": "sec-PLACEHOLDER", "ZOOM_HOST_USER": "host@test.invalid"}


class LocationMatchingTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.parent = self.make_parent()

    def data(self, **changes):
        start = tomorrow(8)
        data = {"group": self.group.pk, "radius_km": 3, "start": start.strftime("%Y-%m-%dT%H:%M"), "end": (start + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M"),
                "children_count": 1, "age_bands": ["3-6"], "requirements": ""}
        data.update(changes)
        return data

    def form(self, **changes):
        return CareRequestForm(self.data(**changes), user=self.parent)

    def test_shared_location_is_stored_only_coarsened(self):
        self.login(self.parent).post(reverse("care:request_new"), self.data(lat="32.073456", lng="34.771234"))
        req = CareRequest.objects.get()
        self.assertEqual((req.origin_lat, req.origin_lng), (32.07, 34.77))
        self.assertEqual(req.area, self.center)  # nearest neighbourhood chosen automatically
        for value in (req.origin_lat, req.origin_lng):
            self.assertAlmostEqual(value / GRID_DEGREES, round(value / GRID_DEGREES), places=6)
        stored = " ".join(str(v) for v in CareRequest.objects.values_list("origin_lat", "origin_lng").get())
        stored += str(list(AuditEvent.objects.values_list("metadata", flat=True)))
        self.assertNotIn("3456", stored)
        self.assertNotIn("1234", stored)

    def test_permission_denied_falls_back_to_manual_area(self):
        """Denied permission simply means no coordinates arrive: choosing an area by hand must work alone."""
        response = self.login(self.parent).post(reverse("care:request_new"), self.data(area=self.near.pk, lat="", lng=""))
        req = CareRequest.objects.get()
        self.assertEqual(response.status_code, 302)
        self.assertEqual((req.area, req.origin_lat, req.origin_lng), (self.near, None, None))
        self.assertEqual(services.request_origin(req), GeoPoint(self.near.lat, self.near.lng))

    def test_missing_location_and_area_is_rejected_with_a_clear_message(self):
        form = self.form()
        self.assertFalse(form.is_valid())
        self.assertIn("area", form.errors)
        self.assertEqual(CareRequest.objects.count(), 0)

    def test_partial_invalid_or_far_away_location_is_rejected(self):
        for bad in ({"lat": "32.07"}, {"lng": "34.77"}, {"lat": "200", "lng": "34.77"}, {"lat": "abc", "lng": "34.77"}, {"lat": "48.85", "lng": "2.35"}):
            self.assertFalse(self.form(**bad).is_valid(), bad)
        far_from_areas = self.form(lat="48.85", lng="2.35")
        far_from_areas.is_valid()
        self.assertIn("מחוץ לאזורי הפיילוט", str(far_from_areas.errors))

    def test_manual_area_wins_when_no_coordinates_and_location_wins_when_given(self):
        form = self.form(area=self.far.pk, lat="32.07", lng="34.77")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["area"], self.center)

    def test_distance_is_measured_from_the_shared_location(self):
        near_caregiver = self.make_caregiver(area=self.near)
        here = self.make_caregiver(area=self.center)
        from_center = services.create_draft(self.parent, group=self.group, area=self.center, radius_km=5, start=tomorrow(8), end=tomorrow(10),
                                            children_count=1, age_bands="3-6", requirements="", origin=GeoPoint(self.near.lat, self.near.lng))
        ranked = services.candidates_for_request(from_center)
        self.assertEqual([c.user for c in ranked], [near_caregiver, here])
        self.assertEqual(ranked[0].distance_km, 0.0)

    def test_radius_boundary(self):
        caregiver = self.make_caregiver(area=self.near, radius=10)
        exact = haversine_km(GeoPoint(self.center.lat, self.center.lng), GeoPoint(self.near.lat, self.near.lng))
        self.assertGreater(exact, 1.0)
        self.assertLess(exact, 2.0)
        inside = self.make_draft(self.parent, radius=2)
        self.assertEqual([c.user for c in services.candidates_for_request(inside)], [caregiver])
        services.cancel(inside, self.parent)
        outside = self.make_draft(self.parent, radius=1)
        self.assertEqual(services.candidates_for_request(outside), [])
        origin = GeoPoint(self.center.lat, self.center.lng)
        just_in = services.find_candidates(self.parent, group_id=self.group.pk, origin=origin, radius_km=exact + 0.001, start=tomorrow(8), end=tomorrow(9))
        just_out = services.find_candidates(self.parent, group_id=self.group.pk, origin=origin, radius_km=exact - 0.001, start=tomorrow(8), end=tomorrow(9))
        self.assertEqual((len(just_in), len(just_out)), (1, 0))

    def test_radius_cannot_exceed_the_pilot_maximum(self):
        self.make_caregiver(area=self.far, radius=15)  # ~14 km away
        origin = GeoPoint(self.center.lat, self.center.lng)
        self.assertEqual(services.find_candidates(self.parent, group_id=self.group.pk, origin=origin, radius_km=500, start=tomorrow(8), end=tomorrow(9)), [])

    def test_other_community_and_unapproved_never_appear_even_when_closest(self):
        other = PilotGroup.objects.create(name="Other community")
        self.make_caregiver(area=self.center, group=other)
        self.make_caregiver(area=self.center, status=VerificationStatus.SUBMITTED)
        self.make_caregiver(area=self.center, status=VerificationStatus.SUSPENDED)
        mine = self.make_caregiver(area=self.near)
        self.login(self.parent).post(reverse("care:request_new"), self.data(lat="32.07", lng="34.77", radius_km=5))
        req = CareRequest.objects.get()
        self.assertEqual([c.user for c in services.candidates_for_request(req)], [mine])
        payload = self.client.get(reverse("care:candidates_json", args=[req.pk])).json()
        self.assertEqual([c["id"] for c in payload["candidates"]], [mine.pk])

    def test_parent_location_is_never_shown_to_the_caregiver(self):
        caregiver = self.make_caregiver()
        self.login(self.parent).post(reverse("care:request_new"), self.data(lat="32.07", lng="34.77"))
        req = services.send_request(CareRequest.objects.get(), self.parent, caregiver.pk)
        html = self.login(caregiver).get(reverse("care:request_detail", args=[req.pk])).content.decode()
        self.assertIn(req.area.name, html)
        for secret in ("32.07", "34.77", "מיקומך המשוער"):
            self.assertNotIn(secret, html)

    def test_form_explains_purpose_asks_only_on_tap_and_claims_no_route(self):
        html = self.login(self.parent).get(reverse("care:request_new")).content.decode()
        self.assertIn('id="use-location"', html)
        self.assertIn("מעוגל לכקילומטר", html)
        self.assertIn('type="hidden" name="lat"', html)
        script = (__import__("django.conf").conf.settings.BASE_DIR / "static" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertEqual(script.count("getCurrentPosition("), 1)
        self.assertIn('btn.addEventListener("click"', script)  # never requested on page load
        self.assertNotIn("watchPosition", script)  # no continuous tracking
        self.make_caregiver()
        self.client.post(reverse("care:request_new"), self.data(lat="32.07", lng="34.77"))
        page = self.client.get(reverse("care:request_detail", args=[CareRequest.objects.get().pk])).content.decode()
        self.assertIn("בקירוב", page)
        for claim in ("זמן הגעה", "דקות נסיעה", "מסלול"):
            self.assertNotIn(claim, page)


class ZoomIntroductionTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.parent, self.caregiver, self.admin = self.make_parent(), self.make_caregiver(), self.make_admin()
        self.req = services.respond(services.send_request(self.make_draft(self.parent), self.parent, self.caregiver.pk), self.caregiver, accept=True)
        self.url = reverse("care:request_detail", args=[self.req.pk])

    @override_settings(**ZOOM)
    def test_api_failure_is_recoverable_and_never_fabricates_a_link(self):
        with mock.patch("integrations.video.request_json", side_effect=ProviderError("Provider returned HTTP 500")):
            self.login(self.parent).post(reverse("care:request_action", args=[self.req.pk]), {"action": "intro_request"})
        self.req.refresh_from_db()
        self.assertIsNotNone(self.req.intro_requested_at)
        self.assertEqual(VideoMeeting.objects.count(), 0)
        page = self.client.get(self.url)
        self.assertContains(page, 'value="video_create"')  # retry button
        self.assertNotContains(page, "zoom.us/j/")
        self.assertTrue(AuditEvent.objects.filter(action="intro.zoom_failed").exists())
        # manual fallback still works...
        self.login(self.admin).post(reverse("ops:request_manual_link", args=[self.req.pk]), {"url": "https://zoom.us/j/777"})
        self.assertEqual(VideoMeeting.objects.get().source, "manual")

    @override_settings(**ZOOM)
    def test_retry_succeeds_and_token_is_reused_from_the_server_cache(self):
        with mock.patch("integrations.video.request_json", side_effect=ProviderError("down")):
            services.request_intro(self.req, self.parent)
        other_parent = self.make_parent()
        second = services.respond(services.send_request(self.make_draft(other_parent, start=tomorrow(14)), other_parent, self.caregiver.pk), self.caregiver, accept=True)
        answers = [{"access_token": "tok", "expires_in": 3599}, {"id": 1, "join_url": "https://zoom.us/j/1"}, {"id": 2, "join_url": "https://zoom.us/j/2"}]
        with mock.patch("integrations.video.request_json", side_effect=answers) as call:
            services.create_video_meeting(self.req, self.parent)
            services.request_intro(second, other_parent)
        self.assertEqual(call.call_count, 3)  # one token request served both meetings
        self.assertEqual(VideoMeeting.objects.count(), 2)

    @override_settings(ZOOM_HOST_MUST_START=True, **ZOOM)
    def test_host_must_start_option_keeps_a_waiting_room(self):
        with mock.patch("integrations.video.request_json", side_effect=[{"access_token": "t"}, {"id": 3, "join_url": "https://zoom.us/j/3"}]) as call:
            services.request_intro(self.req, self.parent)
        zoom_settings = call.call_args_list[1].kwargs["body"]["settings"]
        self.assertEqual((zoom_settings["waiting_room"], zoom_settings["join_before_host"], zoom_settings["auto_recording"]), (True, False, "none"))

    def test_both_participants_see_the_notice_before_joining(self):
        services.set_manual_meeting_link(self.req, self.admin, "https://zoom.us/j/999")
        for person in (self.parent, self.caregiver):
            page = self.login(person).get(reverse("care:video_join", args=[self.req.pk]))
            self.assertContains(page, "אינה מוקלטת")
            self.assertContains(page, "Zoom")
            self.assertNotContains(page, "zoom.us/j/999")  # the link itself is revealed only after agreeing

    def test_zoom_check_command_reports_each_state_without_secrets(self):
        out = io.StringIO()
        call_command("zoom_check", stdout=out)
        self.assertIn("manually pasted links", out.getvalue())
        with override_settings(**ZOOM):
            out = io.StringIO()
            unauthorised = ProviderError("Provider returned HTTP 401")
            unauthorised.status = 401
            with mock.patch("integrations.video.request_json", side_effect=unauthorised):
                call_command("zoom_check", stdout=out)
            self.assertIn("ZOOM_CLIENT_SECRET", out.getvalue())
            self.assertNotIn("sec-PLACEHOLDER", out.getvalue())
            out = io.StringIO()
            listed = {"meetings": [{"id": 55, "topic": "Pilot connection test", "join_url": "https://zoom.us/j/55"}]}
            answers = [{"access_token": "t2", "expires_in": 3599}, {"id": 55, "join_url": "https://zoom.us/j/55"}, listed, {}]
            with mock.patch("integrations.video.request_json", side_effect=answers) as call:
                from django.core.cache import cache

                cache.clear()
                call_command("zoom_check", "--create-test-meeting", stdout=out)
            self.assertIn("Test meeting deleted", out.getvalue())
            self.assertIn("2b. Meeting list readable", out.getvalue())
            self.assertEqual(call.call_args_list[3].args[0], "DELETE")


class SecurityReviewFixTests(PilotTestCase):
    def test_v01_names_cannot_contain_markup_and_map_script_has_no_html_sink_for_names(self):
        for bad in ("<img src=x onerror=alert(1)>", "Dana<script>", "a&b", "x_y", "name1", "<"):
            form = SignupForm({"role": "caregiver", "first_name": bad, "last_name": "Levi", "email": "x@test.invalid", "password": PASSWORD})
            self.assertFalse(form.is_valid(), bad)
            self.assertIn("first_name", form.errors)
        for good in ("דנה", "בן-דוד", "O'Neil", "Anne Marie", "ז׳אן"):
            form = SignupForm({"role": "caregiver", "first_name": good, "last_name": "לוי", "email": "y@test.invalid", "password": PASSWORD})
            self.assertTrue(form.is_valid(), (good, form.errors))
        caregiver = self.make_caregiver()
        response = self.login(caregiver).post(reverse("accounts:profile"), {
            "first_name": "<b>x</b>", "last_name": "Levi", "phone": "", "area": self.center.pk, "service_radius_km": 3, "experience_years": 1, "experience_summary": "s"})
        self.assertEqual(response.status_code, 200)  # rejected, form shown again
        from django.conf import settings

        script = (settings.BASE_DIR / "static" / "js" / "map.js").read_text(encoding="utf-8")
        for sink in ("bindTooltip", "bindPopup", "innerHTML", "insertAdjacentHTML", "document.write"):
            self.assertNotIn(sink, script)

    @override_settings(RATELIMIT_ENABLED=True)
    def test_v03_failed_logins_from_one_visitor_do_not_lock_out_anyone_else(self):
        admin = self.make_admin()
        url = reverse("accounts:login")
        for _ in range(15):  # a stranger guessing at someone else's account
            self.client.post(url, {"username": "victim@test.invalid", "password": "wrong-wrong-1"}, REMOTE_ADDR="203.0.113.9")
        self.assertEqual(self.client.post(url, {"username": "victim@test.invalid", "password": "x"}, REMOTE_ADDR="203.0.113.9").status_code, 429)
        # ...the administrator, from the SAME address (a shared proxy), still gets in
        response = self.client.post(url, {"username": admin.email, "password": PASSWORD}, REMOTE_ADDR="203.0.113.9")
        self.assertEqual(response.status_code, 302)

    @override_settings(RATELIMIT_ENABLED=True)
    def test_v03_guessing_one_account_is_limited_per_visitor_and_across_visitors(self):
        victim = self.make_parent()
        url = reverse("accounts:login")
        codes = [self.client.post(url, {"username": victim.email, "password": f"guess-{i}-xxxx"}, REMOTE_ADDR="198.51.100.1").status_code for i in range(10)]
        self.assertEqual(codes[:8], [200] * 8)
        self.assertEqual(codes[8:], [429, 429])
        self.assertEqual(self.client.post(url, {"username": victim.email, "password": PASSWORD}, REMOTE_ADDR="198.51.100.1").status_code, 429)
        # the real owner on another address is not locked out by that
        self.assertEqual(self.client.post(url, {"username": victim.email, "password": PASSWORD}, REMOTE_ADDR="198.51.100.77").status_code, 302)

    def test_v03_forwarded_header_is_trusted_only_behind_a_configured_proxy(self):
        from django.test import RequestFactory

        request = RequestFactory().get("/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="1.2.3.4, 5.6.7.8")
        self.assertEqual(client_ip(request), "10.0.0.1")
        with override_settings(TRUSTED_PROXY_COUNT=1):
            self.assertEqual(client_ip(request), "5.6.7.8")
        with override_settings(TRUSTED_PROXY_COUNT=2):
            self.assertEqual(client_ip(request), "1.2.3.4")

    def test_v04_emergency_stop_blocks_messages_and_decisions_and_has_a_command_line_path(self):
        parent, caregiver = self.make_parent(), self.make_caregiver()
        req = services.respond(services.send_request(self.make_draft(parent), parent, caregiver.pk), caregiver, accept=True)
        call_command("kill_switch", "on", "--reason", "drill", stdout=io.StringIO())
        attempts = (lambda: services.post_message(req, parent, "hi"), lambda: services.post_message(req, caregiver, "hi"), lambda: services.complete_dry_run(req, parent))
        for blocked in attempts:
            with self.assertRaises(PilotError):
                blocked()
        self.assertFalse(self.login(parent).get(reverse("care:request_detail", args=[req.pk])).context["can_message"])
        self.assertRedirects(self.client.get(reverse("care:request_new")), reverse("home"))  # no request form during a stop
        self.assertTrue(AuditEvent.objects.filter(action="kill_switch.on", actor=None).exists())
        out = io.StringIO()
        call_command("kill_switch", "off", stdout=out)
        self.assertIn("off", out.getvalue())
        services.post_message(req, parent, "hi")

    def test_v05_leaving_or_closing_a_community_ends_its_open_requests(self):
        admin, parent, caregiver = self.make_admin(), self.make_parent(), self.make_caregiver()
        elsewhere = PilotGroup.objects.create(name="Second community")
        Membership.objects.create(user=caregiver, group=elsewhere, status=Membership.Status.ACTIVE)
        sent = services.send_request(self.make_draft(parent), parent, caregiver.pk)
        Membership.objects.filter(user=caregiver, group=self.group).update(status=Membership.Status.REMOVED)  # bypassing the service on purpose
        with self.assertRaises(PilotError):
            services.respond(sent, caregiver, accept=True)  # active elsewhere is not enough
        Membership.objects.filter(user=caregiver, group=self.group).update(status=Membership.Status.ACTIVE)
        accepted = services.respond(sent, caregiver, accept=True)
        set_membership_status(admin, Membership.objects.get(user=caregiver, group=self.group), Membership.Status.REMOVED)
        accepted.refresh_from_db()
        self.assertEqual(accepted.status, CareRequest.Status.CANCELLED)
        other_parent, other_caregiver = self.make_parent(), self.make_caregiver()
        open_one = services.send_request(self.make_draft(other_parent), other_parent, other_caregiver.pk)
        set_group_active(admin, self.group, False)
        open_one.refresh_from_db()
        self.assertEqual(open_one.status, CareRequest.Status.CANCELLED)

    def test_v06_no_messages_before_acceptance_and_one_live_request_per_time_window(self):
        parent, first, second = self.make_parent(), self.make_caregiver(), self.make_caregiver()
        sent = services.send_request(self.make_draft(parent), parent, first.pk)
        for actor in (parent, first):
            with self.assertRaises(PilotError):
                services.post_message(sent, actor, "early")
        with self.assertRaises(PilotError):
            services.send_request(self.make_draft(parent), parent, second.pk)  # same hours, still waiting on the first
        later = services.send_request(self.make_draft(parent, start=tomorrow(14)), parent, second.pk)  # different hours are fine
        self.assertEqual(later.status, CareRequest.Status.SENT)
        services.respond(sent, first, accept=False)
        self.assertEqual(services.send_request(self.make_draft(parent), parent, second.pk).status, CareRequest.Status.SENT)

    def test_v10_demo_accounts_cannot_sign_in_outside_development(self):
        demo = self.make_parent(is_demo=True)
        self.assertEqual(self.client.post(reverse("accounts:login"), {"username": demo.email, "password": PASSWORD}).status_code, 200)
        with override_settings(DEBUG=True):
            self.assertEqual(self.client.post(reverse("accounts:login"), {"username": demo.email, "password": PASSWORD}).status_code, 302)

    def test_v12_the_other_party_is_notified_of_forced_cancellations(self):
        admin, parent, caregiver = self.make_admin(), self.make_parent(), self.make_caregiver()
        services.respond(services.send_request(self.make_draft(parent), parent, caregiver.pk), caregiver, accept=True)
        from accounts.services import set_suspended

        with self.assertLogs("pilot.notifications", level="INFO") as logs:
            set_suspended(caregiver, True, admin)
        self.assertTrue(any(f"user #{parent.pk} " in line and "בוטלה" in line for line in logs.output))

    def test_v09_message_bodies_are_not_logged_outside_development(self):
        from integrations.notifications import notify

        with override_settings(TESTING_NOTIFICATIONS=False), self.assertLogs("pilot.notifications", level="WARNING") as logs:
            notify(self.make_parent(), "subject", "code 123456")
        self.assertNotIn("123456", " ".join(logs.output))


class ConcernReportingTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.admin, self.parent, self.caregiver = self.make_admin(), self.make_parent(), self.make_caregiver()
        self.req = services.respond(services.send_request(self.make_draft(self.parent), self.parent, self.caregiver.pk), self.caregiver, accept=True)
        services.post_message(self.req, self.caregiver, "thread-content-xyz")
        self.url = reverse("pilot:report_concern")

    def test_participant_reports_about_a_request_and_admins_are_alerted(self):
        page = self.login(self.parent).get(self.url, {"request": self.req.pk})
        self.assertContains(page, "100")  # emergency numbers come first
        with self.assertLogs("pilot.notifications", level="INFO") as logs:
            response = self.client.post(self.url, {"request": self.req.pk, "category": "identity", "details": "The person on the call was someone else."})
        self.assertContains(response, "הדיווח התקבל")
        concern = ConcernReport.objects.get()
        self.assertEqual((concern.reporter, concern.about_user, concern.request, concern.status), (self.parent, self.caregiver, self.req, "open"))
        self.assertTrue(any(f"user #{self.admin.pk} " in line for line in logs.output))
        self.assertFalse(any(f"user #{self.caregiver.pk} " in line for line in logs.output))  # the reported person is not tipped off
        self.assertTrue(AuditEvent.objects.filter(action="concern.filed", actor=self.parent).exists())
        self.assertNotIn("someone else", str(list(AuditEvent.objects.values_list("metadata", flat=True))))

    def test_general_report_without_a_request_and_validation(self):
        self.login(self.caregiver).post(self.url, {"category": "other", "details": ""})
        self.assertEqual(ConcernReport.objects.count(), 0)
        self.client.post(self.url, {"category": "other", "details": "Something general."})
        concern = ConcernReport.objects.get()
        self.assertIsNone(concern.request)
        self.assertIsNone(concern.about_user)

    def test_cannot_report_through_someone_elses_request(self):
        outsider = self.make_parent()
        self.assertEqual(self.login(outsider).post(self.url, {"request": self.req.pk, "category": "safety", "details": "x"}).status_code, 403)
        self.assertEqual(ConcernReport.objects.count(), 0)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_admin_queue_response_actions_and_audited_thread_access(self):
        self.login(self.parent).post(self.url, {"request": self.req.pk, "category": "safety", "details": "Worrying behaviour."})
        concern = ConcernReport.objects.get()
        self.login(self.admin)
        self.assertEqual(self.client.get(reverse("ops:dashboard")).context["counts"]["concerns"], 1)
        self.assertContains(self.client.get(reverse("ops:concerns")), reverse("ops:concern_detail", args=[concern.pk]))
        detail = reverse("ops:concern_detail", args=[concern.pk])
        self.assertNotContains(self.client.get(detail), "thread-content-xyz")
        self.assertFalse(AuditEvent.objects.filter(action="concern.thread_viewed").exists())
        self.assertContains(self.client.get(detail, {"thread": "1"}), "thread-content-xyz")
        self.assertTrue(AuditEvent.objects.filter(action="concern.thread_viewed", actor=self.admin).exists())
        self.assertNotContains(self.client.get(reverse("care:request_detail", args=[self.req.pk])), "thread-content-xyz")  # still not readable elsewhere
        self.client.post(reverse("ops:user_suspend", args=[self.caregiver.pk]), {"suspended": "1", "reason": "concern", "next": detail})
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, CareRequest.Status.CANCELLED)
        self.client.post(detail, {"status": "closed", "note": "Suspended and contacted both sides."})
        concern.refresh_from_db()
        self.assertEqual((concern.status, concern.handled_by), ("closed", self.admin))
        self.assertEqual(self.client.get(reverse("ops:dashboard")).context["counts"]["concerns"], 0)
        self.assertTrue(AuditEvent.objects.filter(action="concern.updated", actor=self.admin).exists())

    def test_only_admins_reach_the_queue(self):
        for user in (self.parent, self.caregiver, self.make_coordinator()):
            self.assertEqual(self.login(user).get(reverse("ops:concerns")).status_code, 403)

    def test_report_link_is_offered_on_the_request_and_account_screens(self):
        self.assertContains(self.login(self.caregiver).get(reverse("care:request_detail", args=[self.req.pk])), f"{self.url}?request={self.req.pk}")
        self.assertContains(self.client.get(reverse("accounts:account")), self.url)
