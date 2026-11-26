from datetime import UTC, datetime, timedelta

from django.utils import timezone

from accounts.models import VerificationStatus
from care import services
from care.forms import AvailabilityForm
from care.models import AvailabilityWindow, CareRequest
from integrations.maps import GeoPoint
from pilot.models import ConsentRecord, Membership, PilotGroup
from pilot.services import PilotError

from .base import IL, PilotTestCase, tomorrow


class DiscoveryEligibilityTests(PilotTestCase):
    def setUp(self):
        super().setUp()
        self.parent = self.make_parent()

    def found(self, **kwargs):
        req = self.make_draft(self.parent, **kwargs)
        return [c.user for c in services.candidates_for_request(req)]

    def test_fully_eligible_caregiver_is_found_with_explanations(self):
        caregiver = self.make_caregiver()
        req = self.make_draft(self.parent)
        (candidate,) = services.candidates_for_request(req)
        self.assertEqual(candidate.user, caregiver)
        self.assertEqual(len(candidate.reasons), 4)
        self.assertEqual(candidate.window.caregiver, caregiver)
        self.assertTrue(all(isinstance(reason, str) and reason for reason in candidate.reasons))

    def test_every_non_approved_status_is_hidden(self):
        for status in VerificationStatus.values:
            if status != VerificationStatus.APPROVED:
                self.make_caregiver(status=status)
        self.assertEqual(self.found(), [])

    def test_unverified_email_suspended_or_inactive_are_hidden(self):
        self.make_caregiver(email_verified_at=None)
        self.make_caregiver(is_suspended=True)
        self.make_caregiver(is_active=False)
        self.assertEqual(self.found(), [])

    def test_consent_missing_withdrawn_or_outdated_hides_caregiver(self):
        self.make_caregiver(ready=False)  # no membership, no consent
        no_consent = self.make_caregiver(ready=False)
        Membership.objects.create(user=no_consent, group=self.group, status=Membership.Status.ACTIVE)
        withdrawn = self.make_caregiver()
        ConsentRecord.objects.filter(user=withdrawn).update(withdrawn_at=timezone.now())
        outdated = self.make_caregiver()
        ConsentRecord.objects.filter(user=outdated).update(version="older")
        self.assertEqual(self.found(), [])

    def test_other_group_pending_or_removed_membership_hides_caregiver(self):
        other = PilotGroup.objects.create(name="Other group")
        self.make_caregiver(group=other)
        for status in (Membership.Status.PENDING, Membership.Status.REMOVED):
            caregiver = self.make_caregiver()
            Membership.objects.filter(user=caregiver).update(status=status)
        inactive_group = self.make_caregiver()
        self.assertEqual(self.found(), [inactive_group])
        PilotGroup.objects.filter(pk=self.group.pk).update(is_active=False)
        with self.assertRaises(PilotError):  # the parent's group itself is now inactive
            self.found()

    def test_unavailable_now_hides_immediately(self):
        caregiver = self.make_caregiver()
        self.login(caregiver).post("/care/availability/unavailable/", {"unavailable": "1"})
        self.assertEqual(self.found(), [])
        self.client.post("/care/availability/unavailable/", {"unavailable": "0"})
        self.assertEqual(self.found(), [caregiver])

    def test_availability_must_cover_the_whole_window(self):
        self.make_caregiver(available=False)
        partial = self.make_caregiver(available=False)
        AvailabilityWindow.objects.create(caregiver=partial, start=tomorrow(9), end=tomorrow(20))  # starts an hour late
        exact = self.make_caregiver(available=False)
        AvailabilityWindow.objects.create(caregiver=exact, start=tomorrow(8), end=tomorrow(11))
        self.assertEqual(self.found(start=tomorrow(8), end=tomorrow(11)), [exact])

    def test_distance_respects_parent_radius_and_caregiver_service_radius(self):
        near = self.make_caregiver(area=self.near, radius=5)
        self.make_caregiver(area=self.far, radius=15)  # outside the parent's radius
        self.make_caregiver(area=self.near, radius=1)  # parent is outside this caregiver's own radius (~1.1 km)
        self.assertEqual(self.found(radius=5), [near])

    def test_results_are_ranked_by_distance_only(self):
        here = self.make_caregiver(area=self.center)  # created first and with less experience: neither may matter
        near = self.make_caregiver(area=self.near)
        near.caregiver_profile.experience_years = 40
        near.caregiver_profile.save()
        far_but_in_range = self.make_caregiver(area=self.near)
        self.assertEqual(self.found()[0], here)
        self.assertEqual(set(self.found()[1:]), {near, far_but_in_range})
        far_but_in_range.delete()
        self.assertEqual(self.found(), [here, near])

    def test_caregiver_with_overlapping_accepted_request_is_hidden(self):
        caregiver = self.make_caregiver()
        first = services.send_request(self.make_draft(self.parent), self.parent, caregiver.pk)
        self.assertEqual(self.found(), [caregiver])  # a merely "sent" request does not block
        services.respond(first, caregiver, accept=True)
        self.assertEqual(self.found(), [])
        self.assertEqual(self.found(start=tomorrow(14), end=tomorrow(16)), [caregiver])

    def test_parent_must_be_an_eligible_group_member(self):
        self.make_caregiver()
        outsider = self.make_parent(ready=False)
        origin = GeoPoint(self.center.lat, self.center.lng)
        with self.assertRaises(PilotError):
            services.find_candidates(outsider, group_id=self.group.pk, origin=origin, radius_km=5, start=tomorrow(8), end=tomorrow(9))
        caregiver_as_searcher = self.make_caregiver()
        with self.assertRaises(PilotError):
            services.find_candidates(caregiver_as_searcher, group_id=self.group.pk, origin=origin, radius_km=5, start=tomorrow(8), end=tomorrow(9))

    def test_map_bounds_filter(self):
        here, near = self.make_caregiver(area=self.center), self.make_caregiver(area=self.near)
        req = self.make_draft(self.parent)
        point = services.display_point(near)
        box = [point.lat - 0.001, point.lng - 0.001, point.lat + 0.001, point.lng + 0.001]
        self.assertEqual([c.user for c in services.candidates_for_request(req, bbox=box)], [near])
        self.assertEqual(len(services.candidates_for_request(req)), 2)
        self.assertNotEqual(services.display_point(here), services.display_point(near))

    def test_display_point_is_coarse_and_never_the_stored_coordinate_precision(self):
        self.center.lat, self.center.lng = 32.071234, 34.774321
        self.center.save()
        caregiver = self.make_caregiver()
        point = services.display_point(caregiver)
        self.assertLess(abs(point.lat - 32.07), 0.006)
        self.assertNotIn("1234", f"{point.lat}")


class TimeZoneTests(PilotTestCase):
    def test_form_input_is_interpreted_as_israel_time(self):
        caregiver = self.make_caregiver(available=False)
        day = tomorrow(0, days=3)
        form = AvailabilityForm({"start": day.strftime("%Y-%m-%dT08:00"), "end": day.strftime("%Y-%m-%dT12:00")})
        self.assertTrue(form.is_valid(), form.errors)
        window = form.save(commit=False)
        window.caregiver = caregiver
        window.save()
        window.refresh_from_db()
        self.assertEqual(window.start.astimezone(IL).hour, 8)
        self.assertNotEqual(window.start.astimezone(UTC).hour, 8)  # stored in UTC, not naive local

    def test_same_wall_clock_window_matches_across_utc_representation(self):
        parent, caregiver = self.make_parent(), self.make_caregiver(available=False)
        start_il = tomorrow(7)
        AvailabilityWindow.objects.create(caregiver=caregiver, start=start_il.astimezone(UTC), end=(start_il + timedelta(hours=5)).astimezone(UTC))
        req = self.make_draft(parent, start=start_il + timedelta(hours=1), end=start_il + timedelta(hours=4))
        self.assertEqual([c.user for c in services.candidates_for_request(req)], [caregiver])

    def test_daylight_saving_change_does_not_shift_or_break_windows(self):
        """Israel leaves DST on the last Sunday of October: 01:00-02:00 local time happens twice."""
        year = timezone.now().year + 1
        last_sunday = max(d for d in (datetime(year, 10, day) for day in range(25, 32)) if d.weekday() == 6)
        before = datetime(year, 10, last_sunday.day - 1, 22, 0, tzinfo=IL)  # Saturday 22:00, UTC+3
        after = datetime(year, 10, last_sunday.day, 6, 0, tzinfo=IL)  # Sunday 06:00, UTC+2
        self.assertEqual(before.utcoffset(), timedelta(hours=3))
        self.assertEqual(after.utcoffset(), timedelta(hours=2))
        self.assertEqual(after - before, timedelta(hours=8))  # wall clock says 8h; real elapsed time is 9h
        self.assertEqual(after.astimezone(UTC) - before.astimezone(UTC), timedelta(hours=9))
        caregiver = self.make_caregiver(available=False)
        AvailabilityWindow.objects.create(caregiver=caregiver, start=before, end=after)
        covered = services.eligible_caregivers(self.group.pk, datetime(year, 10, last_sunday.day, 4, 0, tzinfo=IL), after)
        too_late = services.eligible_caregivers(self.group.pk, datetime(year, 10, last_sunday.day, 4, 0, tzinfo=IL), after + timedelta(minutes=1))
        self.assertEqual(list(covered), [caregiver])
        self.assertEqual(list(too_late), [])

    def test_request_window_rules(self):
        parent = self.make_parent()
        with self.assertRaises(PilotError):
            self.make_draft(parent, start=timezone.now() - timedelta(minutes=1))
        with self.assertRaises(PilotError):
            self.make_draft(parent, start=tomorrow(8), end=tomorrow(8))
        with self.assertRaises(PilotError):
            self.make_draft(parent, start=tomorrow(8), end=tomorrow(8) + timedelta(hours=13))
        self.assertEqual(CareRequest.objects.count(), 0)
