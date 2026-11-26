"""Zoom introductions against mocked Zoom answers only. No test here may reach the network."""

from unittest import mock

from django.test import override_settings
from django.urls import reverse

from care import services
from care.models import VideoMeeting
from integrations.http import ProviderError
from pilot.models import AuditEvent
from pilot.services import PilotError

from .base import PilotTestCase

ZOOM = {"VIDEO_PROVIDER": "zoom", "ZOOM_ACCOUNT_ID": "acct", "ZOOM_CLIENT_ID": "cid", "ZOOM_CLIENT_SECRET": "sec-PLACEHOLDER", "ZOOM_HOST_USER": "host@test.invalid"}
TOKEN = {"access_token": "tok-PLACEHOLDER", "expires_in": 3599}
CREATED = {"id": 85746352, "join_url": "https://us02web.zoom.us/j/85746352?pwd=x", "start_url": "https://zoom.us/s/85746352?zak=host"}


def http_error(status: int) -> ProviderError:
    error = ProviderError(f"Provider returned HTTP {status}")
    error.status = status
    return error


class ZoomTestCase(PilotTestCase):
    def setUp(self):
        super().setUp()
        guard = mock.patch("integrations.http.urllib.request.urlopen", side_effect=AssertionError("a test tried to reach the network"))
        guard.start()
        self.addCleanup(guard.stop)
        self.parent, self.caregiver, self.admin = self.make_parent(), self.make_caregiver(), self.make_admin()
        self.req = services.respond(services.send_request(self.make_draft(self.parent), self.parent, self.caregiver.pk), self.caregiver, accept=True)
        self.action = reverse("care:request_action", args=[self.req.pk])

    def flash(self, response) -> str:
        return " ".join(str(m) for m in response.context["messages"])


@override_settings(**ZOOM)
class ZoomConfirmationTests(ZoomTestCase):
    def test_meeting_is_reported_only_when_zoom_confirms_it(self):
        with mock.patch("integrations.video.request_json", side_effect=[TOKEN, CREATED]):
            response = self.login(self.parent).post(self.action, {"action": "intro_request"}, follow=True)
        self.assertIn("שיחת ה-Zoom נוצרה", self.flash(response))
        meeting = VideoMeeting.objects.get()
        self.assertEqual((meeting.source, meeting.external_id), ("zoom", "85746352"))
        self.assertNotIn("zak=", meeting.join_url)

    def test_an_answer_without_a_meeting_id_is_not_a_meeting(self):
        with mock.patch("integrations.video.request_json", side_effect=[TOKEN, {"join_url": "https://zoom.us/j/1"}]):
            response = self.login(self.parent).post(self.action, {"action": "intro_request"}, follow=True)
        self.assertEqual(VideoMeeting.objects.count(), 0)
        self.assertIn("לא קיבלנו מ-Zoom אישור", self.flash(response))  # a "success" without an id is an unknown outcome
        self.assertNotContains(response, "zoom.us/j/1")
        self.assertContains(response, 'value="video_create"')  # retry offered

    def test_an_answer_with_a_foreign_join_link_is_not_a_meeting(self):
        with mock.patch("integrations.video.request_json", side_effect=[TOKEN, {"id": 5, "join_url": "https://evil.example/j/5"}]):
            with self.assertRaises(PilotError):
                services.create_video_meeting(self.req, self.parent)
        self.assertEqual(VideoMeeting.objects.count(), 0)

    def test_api_failures_leave_the_manual_fallback_open(self):
        for failure in (http_error(500), http_error(429), ProviderError("Provider is unreachable (network problem or timeout)")):
            with mock.patch("integrations.video.request_json", side_effect=[TOKEN, failure]):
                with self.assertRaises(PilotError):
                    services.create_video_meeting(self.req, self.parent)
            from django.core.cache import cache

            cache.clear()
        self.assertEqual(VideoMeeting.objects.count(), 0)
        services.set_manual_meeting_link(self.req, self.admin, "https://zoom.us/j/4242")
        self.assertEqual(VideoMeeting.objects.get().source, "manual")

    def test_a_rejected_cached_token_is_replaced_once(self):
        with mock.patch("integrations.video.request_json", side_effect=[TOKEN, http_error(401), TOKEN, CREATED]) as call:
            services.create_video_meeting(self.req, self.parent)
        self.assertEqual(call.call_count, 4)
        self.assertEqual(VideoMeeting.objects.count(), 1)

    def test_repeated_token_rejection_stops_after_one_retry(self):
        with mock.patch("integrations.video.request_json", side_effect=[TOKEN, http_error(401), TOKEN, http_error(401)]) as call:
            with self.assertRaises(PilotError):
                services.create_video_meeting(self.req, self.parent)
        self.assertEqual(call.call_count, 4)
        self.assertEqual(VideoMeeting.objects.count(), 0)


class ZoomCredentialsTests(ZoomTestCase):
    @override_settings(VIDEO_PROVIDER="zoom")
    def test_missing_credentials_never_call_zoom_and_say_staff_will_add_a_link(self):
        with mock.patch("integrations.video.request_json") as call:
            response = self.login(self.parent).post(self.action, {"action": "intro_request"}, follow=True)
        call.assert_not_called()
        self.assertEqual(VideoMeeting.objects.count(), 0)
        self.assertIn("צוות הפיילוט יוסיף קישור", self.flash(response))


@override_settings(**ZOOM)
class ZoomCleanupTests(ZoomTestCase):
    def make_meeting(self):
        with mock.patch("integrations.video.request_json", side_effect=[TOKEN, CREATED]):
            return services.create_video_meeting(self.req, self.parent)

    def test_closing_the_request_deletes_the_meeting_at_zoom(self):
        self.make_meeting()
        with mock.patch("integrations.video.request_json", return_value={}) as call, self.captureOnCommitCallbacks(execute=True):
            services.cancel(self.req, self.parent)
        method, url = call.call_args.args[:2]
        self.assertEqual((method, url), ("DELETE", "https://api.zoom.us/v2/meetings/85746352"))
        self.assertTrue(AuditEvent.objects.filter(action="video.zoom_deleted").exists())

    def test_completed_trial_also_removes_the_meeting(self):
        self.make_meeting()
        with mock.patch("integrations.video.request_json", return_value={}) as call, self.captureOnCommitCallbacks(execute=True):
            services.complete_dry_run(self.req, self.parent)
        self.assertEqual(call.call_args.args[0], "DELETE")

    def test_a_zoom_failure_never_blocks_closing_the_request(self):
        self.make_meeting()
        with mock.patch("integrations.video.request_json", side_effect=http_error(403)), self.captureOnCommitCallbacks(execute=True):
            services.cancel(self.req, self.parent)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "cancelled")
        self.assertEqual(AuditEvent.objects.get(action="video.zoom_delete_failed").metadata, {"http_status": 403})

    def test_already_deleted_at_zoom_counts_as_done(self):
        self.make_meeting()
        with mock.patch("integrations.video.request_json", side_effect=http_error(404)), self.captureOnCommitCallbacks(execute=True):
            services.cancel(self.req, self.parent)
        self.assertTrue(AuditEvent.objects.filter(action="video.zoom_deleted").exists())

    def test_manual_links_are_left_alone(self):
        services.set_manual_meeting_link(self.req, self.admin, "https://zoom.us/j/4242")
        with mock.patch("integrations.video.request_json") as call, self.captureOnCommitCallbacks(execute=True):
            services.cancel(self.req, self.parent)
        call.assert_not_called()
