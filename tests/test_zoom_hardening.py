"""Zoom hardening: no blind duplicate meetings after a timeout, and tokens that never leave process memory.

Mocked Zoom answers only; the shared ZoomTestCase blocks any real network access.
"""

import socket
import urllib.error
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from care import services
from care.models import CareRequest, VideoMeeting
from integrations import video
from integrations.http import ProviderError, request_json
from pilot.models import AuditEvent
from pilot.services import PilotError

from .base import PilotTestCase
from .test_zoom_meetings import CREATED, TOKEN, ZOOM, ZoomTestCase, http_error


def uncertain_error(message="Provider is unreachable (network problem or timeout)", status=None) -> ProviderError:
    return ProviderError(message, status=status, uncertain=True)


def listing(*meetings) -> dict:
    return {"meetings": list(meetings), "next_page_token": ""}


@override_settings(**ZOOM)
class ZoomDuplicateProtectionTests(ZoomTestCase):
    """Zoom has no idempotency key for creating meetings: a timeout must never lead to a blind second create."""

    def age_attempt(self, seconds=31):
        CareRequest.objects.filter(pk=self.req.pk).update(zoom_attempt_at=timezone.now() - timedelta(seconds=seconds))
        self.req.refresh_from_db()

    def timeout_after_create(self):
        with mock.patch("integrations.video.request_json", side_effect=[TOKEN, uncertain_error()]) as call:
            with self.assertRaises(PilotError) as raised:
                services.create_video_meeting(self.req, self.parent)
        self.req.refresh_from_db()
        return call, str(raised.exception)

    @staticmethod
    def creates(call):
        return [c for c in call.call_args_list if c.args[0] == "POST" and "/meetings" in c.args[1]]

    def test_timeout_after_create_is_recorded_as_unconfirmed_not_failed(self):
        call, message = self.timeout_after_create()
        self.assertEqual(self.req.zoom_attempt_state, "uncertain")
        self.assertIn("כדי לא ליצור שיחה כפולה", message)
        self.assertEqual(VideoMeeting.objects.count(), 0)
        self.assertEqual(AuditEvent.objects.get(action="video.zoom_unconfirmed").metadata, {"step": "create", "http_status": None})
        topic = call.call_args_list[1].kwargs["body"]["topic"]
        self.assertEqual(topic, f"Pilot introduction #{self.req.pk} ref {self.req.zoom_attempt_ref}")
        self.assertNotIn(self.parent.first_name, topic)

    def test_an_immediate_retry_does_not_call_zoom_at_all(self):
        self.timeout_after_create()
        with mock.patch("integrations.video.request_json") as call:
            with self.assertRaises(PilotError):
                services.create_video_meeting(self.req, self.parent)
        call.assert_not_called()

    def test_retry_adopts_the_meeting_zoom_did_create(self):
        self.timeout_after_create()
        ref = self.req.zoom_attempt_ref
        self.age_attempt()
        found = listing({"id": 111, "topic": f"Pilot introduction #{self.req.pk} ref {ref}", "join_url": "https://zoom.us/j/111"},
                        {"id": 222, "topic": "Another meeting", "join_url": "https://zoom.us/j/222"})
        with mock.patch("integrations.video.request_json", side_effect=[found]) as call:
            meeting = services.create_video_meeting(self.req, self.parent)
        self.assertEqual(self.creates(call), [])  # nothing created
        self.assertEqual(call.call_args.args[0], "GET")
        self.assertIn("type=scheduled", call.call_args.args[1])
        self.assertEqual((meeting.external_id, meeting.join_url), ("111", "https://zoom.us/j/111"))
        self.req.refresh_from_db()
        self.assertEqual(self.req.zoom_attempt_state, "")
        self.assertTrue(AuditEvent.objects.filter(action="video.zoom_reconciled").exists())

    def test_retry_creates_only_after_zoom_lists_no_such_meeting(self):
        self.timeout_after_create()
        self.age_attempt()
        with mock.patch("integrations.video.request_json", side_effect=[listing(), CREATED]) as call:
            services.create_video_meeting(self.req, self.parent)
        self.assertEqual(len(self.creates(call)), 1)
        self.assertIn(f"ref {self.req.zoom_attempt_ref}", self.creates(call)[0].kwargs["body"]["topic"])  # same reference kept
        self.assertEqual(VideoMeeting.objects.count(), 1)

    def test_if_zoom_cannot_be_checked_nothing_is_created(self):
        self.timeout_after_create()
        self.age_attempt()
        with mock.patch("integrations.video.request_json", side_effect=[http_error(403)]) as call:  # list scope missing
            with self.assertRaises(PilotError) as raised:
                services.create_video_meeting(self.req, self.parent)
        self.assertEqual(self.creates(call), [])
        self.assertIn("צוות הפיילוט יוסיף קישור", str(raised.exception))
        self.req.refresh_from_db()
        self.assertEqual(self.req.zoom_attempt_state, "uncertain")
        page = self.login(self.admin).get(reverse("care:request_detail", args=[self.req.pk]))
        self.assertContains(page, f"ref {self.req.zoom_attempt_ref}")  # staff can look it up in Zoom before pasting a link

    def test_duplicates_found_are_reduced_to_one(self):
        self.timeout_after_create()
        ref = self.req.zoom_attempt_ref
        self.age_attempt()
        found = listing({"id": 1, "topic": f"x ref {ref}", "join_url": "https://zoom.us/j/1"}, {"id": 2, "topic": f"x ref {ref}", "join_url": "https://zoom.us/j/2"})
        with mock.patch("integrations.video.request_json", side_effect=[found, {}]) as call:
            meeting = services.create_video_meeting(self.req, self.parent)
        self.assertEqual(meeting.external_id, "1")
        self.assertEqual(call.call_args.args[:2], ("DELETE", "https://api.zoom.us/v2/meetings/2"))

    def test_a_second_click_while_creating_is_refused(self):
        CareRequest.objects.filter(pk=self.req.pk).update(zoom_attempt_state="in_progress", zoom_attempt_at=timezone.now())
        with mock.patch("integrations.video.request_json") as call:
            with self.assertRaises(PilotError) as raised:
                services.create_video_meeting(self.req, self.caregiver)
        call.assert_not_called()
        self.assertIn("כבר מתבצעת", str(raised.exception))

    def test_an_abandoned_attempt_is_checked_before_creating(self):
        CareRequest.objects.filter(pk=self.req.pk).update(zoom_attempt_state="in_progress", zoom_attempt_ref="abc123abc123")
        self.age_attempt(seconds=150)
        with mock.patch("integrations.video.request_json", side_effect=[TOKEN, listing(), CREATED]) as call:
            services.create_video_meeting(self.req, self.parent)
        self.assertEqual([c.args[0] for c in call.call_args_list], ["POST", "GET", "POST"])  # token, check, then create
        self.assertIn("ref abc123abc123", call.call_args.kwargs["body"]["topic"])

    def test_a_definite_rejection_allows_a_normal_retry(self):
        with mock.patch("integrations.video.request_json", side_effect=[TOKEN, http_error(400)]):
            with self.assertRaises(PilotError):
                services.create_video_meeting(self.req, self.parent)
        self.req.refresh_from_db()
        self.assertEqual(self.req.zoom_attempt_state, "")
        with mock.patch("integrations.video.request_json", side_effect=[CREATED]):
            services.create_video_meeting(self.req, self.parent)
        self.assertEqual(VideoMeeting.objects.count(), 1)

    def test_server_error_on_create_counts_as_unconfirmed(self):
        with mock.patch("integrations.video.request_json", side_effect=[TOKEN, uncertain_error("Provider returned HTTP 503", status=503)]):
            with self.assertRaises(PilotError):
                services.create_video_meeting(self.req, self.parent)
        self.req.refresh_from_db()
        self.assertEqual(self.req.zoom_attempt_state, "uncertain")

    def test_request_closed_during_the_call_removes_the_new_meeting(self):
        def create_while_parent_cancels(method, url, **kwargs):
            if "oauth" in url:
                return TOKEN
            if method == "POST":
                services.cancel(CareRequest.objects.get(pk=self.req.pk), self.parent)
                return CREATED
            return {}

        with mock.patch("integrations.video.request_json", side_effect=create_while_parent_cancels) as call:
            with self.assertRaises(PilotError):
                services.create_video_meeting(self.req, self.parent)
        self.assertEqual(VideoMeeting.objects.count(), 0)
        self.assertEqual(call.call_args.args[:2], ("DELETE", "https://api.zoom.us/v2/meetings/85746352"))

    def test_the_page_explains_an_unconfirmed_attempt_to_the_parent(self):
        self.timeout_after_create()
        CareRequest.objects.filter(pk=self.req.pk).update(intro_requested_at=timezone.now())
        page = self.login(self.parent).get(reverse("care:request_detail", args=[self.req.pk]))
        self.assertContains(page, "בניסיון הבא נבדוק קודם ב-Zoom")
        self.assertContains(page, 'value="video_create"')


class OutcomeClassificationTests(PilotTestCase):
    """Which network failures may hide a completed write (that decides whether a retry must check first)."""

    def call(self, method, error):
        with mock.patch("integrations.http.urllib.request.urlopen", side_effect=error):
            with self.assertRaises(ProviderError) as raised:
                request_json(method, "https://api.zoom.us/v2/x", body={} if method == "POST" else None)
        return raised.exception

    def test_classification(self):
        self.assertTrue(self.call("POST", urllib.error.URLError(TimeoutError("timed out"))).uncertain)
        self.assertTrue(self.call("POST", TimeoutError()).uncertain)
        self.assertTrue(self.call("POST", urllib.error.HTTPError("u", 503, "x", {}, None)).uncertain)
        self.assertFalse(self.call("POST", urllib.error.HTTPError("u", 400, "x", {}, None)).uncertain)
        self.assertFalse(self.call("POST", urllib.error.URLError(socket.gaierror("no such host"))).uncertain)
        self.assertFalse(self.call("POST", urllib.error.URLError(ConnectionRefusedError())).uncertain)
        self.assertFalse(self.call("GET", urllib.error.URLError(TimeoutError("timed out"))).uncertain)
        self.assertEqual(self.call("POST", urllib.error.HTTPError("u", 429, "x", {}, None)).status, 429)


@override_settings(**ZOOM)
class ZoomTokenStorageTests(ZoomTestCase):
    def test_token_is_held_in_process_memory_only(self):
        with mock.patch("integrations.video.request_json", side_effect=[TOKEN, CREATED]):
            services.create_video_meeting(self.req, self.parent)
        stored = b"".join(v if isinstance(v, bytes) else repr(v).encode() for v in cache._cache.values())
        self.assertNotIn(b"tok-PLACEHOLDER", stored)
        self.assertIn("tok-PLACEHOLDER", [token for token, _expiry in video._TOKENS.values()])
        with open(video.__file__, encoding="utf-8") as source:
            self.assertNotIn("django.core.cache", source.read())  # no path from tokens into the (database) cache

    def test_tokens_and_secrets_never_reach_audit_pages_or_messages(self):
        for answers in ([TOKEN, uncertain_error()], [http_error(401)], [TOKEN, http_error(500)], [TOKEN, http_error(401), http_error(401)]):
            video.forget_all_tokens()
            CareRequest.objects.filter(pk=self.req.pk).update(zoom_attempt_state="", zoom_attempt_at=None)
            with mock.patch("integrations.video.request_json", side_effect=answers):
                response = self.login(self.parent).post(self.action, {"action": "video_create"}, follow=True)
            for text in (response.content.decode(), self.flash(response)):
                for secret in ("tok-PLACEHOLDER", "sec-PLACEHOLDER", "Bearer", "Basic "):
                    self.assertNotIn(secret, text)
        everything = " ".join(f"{e.action} {e.metadata}" for e in AuditEvent.objects.all())
        for secret in ("tok-PLACEHOLDER", "sec-PLACEHOLDER", "Bearer"):
            self.assertNotIn(secret, everything)

    def test_a_rejected_token_is_dropped_from_memory(self):
        with mock.patch("integrations.video.request_json", side_effect=[TOKEN, http_error(401), {"access_token": "tok-NEW", "expires_in": 3599}, CREATED]):
            services.create_video_meeting(self.req, self.parent)
        self.assertEqual([token for token, _expiry in video._TOKENS.values()], ["tok-NEW"])
