"""Checks that matter for a hosted deployment."""

import io

from django.core.management import call_command
from django.test import override_settings

from pilot.models import Area

from .base import PilotTestCase


class DeploymentTests(PilotTestCase):
    def test_health_probe_answers_on_any_host_and_reveals_nothing(self):
        response = self.client.get("/healthz", HTTP_HOST="172.19.3.2:8080")  # an internal address, not in ALLOWED_HOSTS
        self.assertEqual((response.status_code, response.content), (200, b"ok"))
        self.assertEqual(self.client.get("/", HTTP_HOST="evil.example").status_code, 400)  # every other page still validates the host

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_health_probe_is_not_redirected_but_pages_are(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertEqual(self.client.get("/").status_code, 301)

    def test_add_area_stores_a_rounded_centre_and_rejects_foreign_coordinates(self):
        call_command("add_area", "Real area", "Real city", "32.123456", "34.987654", stdout=io.StringIO())
        area = Area.objects.get(name="Real area")
        self.assertEqual((area.lat, area.lng, area.is_demo), (32.12, 34.99, False))
        with self.assertRaises(Exception):  # noqa: B017 - CommandError
            call_command("add_area", "Paris", "FR", "48.85", "2.35", stdout=io.StringIO())

    def test_preflight_fails_on_a_development_setup_and_names_the_reasons(self):
        self.make_parent(is_demo=True)
        out = io.StringIO()
        with self.assertRaises(SystemExit):
            call_command("pilot_preflight", stdout=out)
        report = out.getvalue()
        expected = ("[FAIL] Shared (database) cache is configured", "[FAIL] Real e-mail (SMTP) is configured",
                    "[FAIL] No demo accounts or demo data (1 demo records found)", "[OK  ] Real child handover is disabled in code",
                    "[OK  ] Live location sharing is off (default)", "NOT READY")
        for line in expected:
            self.assertIn(line, report)

    def test_static_route_does_not_need_the_manifest_at_start_up(self):
        response = self.client.get("/favicon.ico")
        self.assertEqual((response.status_code, response["Location"]), (302, "/static/icons/icon.svg"))
