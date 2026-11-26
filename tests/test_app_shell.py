"""The mobile app shell: bottom navigation, sub-screens, account hub, installable-app files."""

from django.conf import settings
from django.urls import reverse

from care import services

from .base import PilotTestCase


class AppShellTests(PilotTestCase):
    def tabs(self, response):
        html = response.content.decode()
        if 'class="tabbar"' not in html:
            return None
        nav = html.split('class="tabbar"', 1)[1].split("</nav>", 1)[0]
        links = [part.split('"', 1)[0] for part in nav.split('href="')[1:]]
        return [link for link in links if not link.startswith("#")]  # skip icon references

    def test_bottom_navigation_matches_each_role(self):
        self.assertEqual(self.tabs(self.login(self.make_parent()).get(reverse("home"))),
                         [reverse("home"), reverse("care:request_list"), reverse("care:request_new"), reverse("accounts:account")])
        self.assertEqual(self.tabs(self.login(self.make_caregiver()).get(reverse("home"))),
                         [reverse("home"), reverse("care:request_list"), reverse("care:availability"), reverse("accounts:account")])
        admin_tabs = self.tabs(self.login(self.make_admin()).get(reverse("ops:dashboard")))
        self.assertEqual(len(admin_tabs), 5)
        self.assertTrue(all(url.startswith("/ops/") for url in admin_tabs))

    def test_no_navigation_for_anonymous_suspended_or_coordinator(self):
        self.assertIsNone(self.tabs(self.client.get(reverse("home"))))
        self.assertIsNone(self.tabs(self.login(self.make_coordinator()).get(reverse("pilot:coordinator"))))
        self.assertIsNone(self.tabs(self.login(self.make_parent(is_suspended=True)).get(reverse("home"))))

    def test_current_tab_is_marked_for_assistive_technology(self):
        html = self.login(self.make_caregiver()).get(reverse("care:availability")).content.decode()
        self.assertEqual(html.count('aria-current="page"'), 1)
        self.assertIn(f'href="{reverse("care:availability")}" aria-current="page"', html)

    def test_sub_screens_have_back_button_and_no_tab_bar(self):
        parent = self.make_parent()
        self.make_caregiver()
        draft = self.make_draft(parent)
        self.login(parent)
        for url in (reverse("care:request_new"), reverse("care:request_detail", args=[draft.pk]), reverse("accounts:profile"), reverse("accounts:consent")):
            response = self.client.get(url)
            self.assertIsNone(self.tabs(response), url)
            self.assertContains(response, 'aria-label="חזרה"')
            self.assertContains(response, "ללא העברת ילדים בפועל")  # the dry-run strip never disappears

    def test_caregiver_badge_counts_requests_waiting_for_an_answer(self):
        parent, caregiver = self.make_parent(), self.make_caregiver()
        self.assertEqual(self.login(caregiver).get(reverse("home")).context["nav_badge"], 0)
        req = services.send_request(self.make_draft(parent), parent, caregiver.pk)
        response = self.client.get(reverse("home"))
        self.assertEqual(response.context["nav_badge"], 1)
        self.assertContains(response, 'class="count"')
        services.respond(req, caregiver, accept=True)
        self.assertEqual(self.client.get(reverse("home")).context["nav_badge"], 0)
        self.assertEqual(self.login(parent).get(reverse("home")).context["nav_badge"], 0)

    def test_home_shows_next_step_then_the_main_action(self):
        newcomer = self.make_parent(ready=False)
        response = self.login(newcomer).get(reverse("home"))
        self.assertEqual(response.context["next_step"]["url"], "accounts:consent")
        self.assertContains(response, 'role="progressbar"')
        ready = self.make_parent()
        self.make_draft(ready)
        response = self.login(ready).get(reverse("home"))
        self.assertIsNone(response.context["next_step"])
        self.assertEqual(len(response.context["active_requests"]), 1)
        self.assertContains(response, f'href="{reverse("care:request_new")}"')

    def test_account_hub_is_for_participants_only(self):
        self.assertContains(self.login(self.make_parent()).get(reverse("accounts:account")), reverse("accounts:delete_account"))
        self.assertEqual(self.login(self.make_admin()).get(reverse("accounts:account")).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("accounts:account")).status_code, 302)

    def test_caregiver_answer_buttons_are_in_a_sticky_action_bar(self):
        parent, caregiver = self.make_parent(), self.make_caregiver()
        req = services.send_request(self.make_draft(parent), parent, caregiver.pk)
        html = self.login(caregiver).get(reverse("care:request_detail", args=[req.pk])).content.decode()
        bar = html.split('class="actionbar"', 1)[1].split("</form>", 1)[0]
        self.assertIn('value="accept"', bar)
        self.assertIn('value="decline"', bar)

    def test_destructive_actions_ask_for_confirmation(self):
        parent = self.make_parent()
        req = self.make_draft(parent)
        self.assertContains(self.login(parent).get(reverse("care:request_detail", args=[req.pk])), "data-confirm=")
        self.assertContains(self.login(self.make_admin()).get(reverse("ops:dashboard")), "data-confirm=")

    def test_no_ui_implies_real_handover_ratings_or_photos(self):
        parent, caregiver = self.make_parent(), self.make_caregiver()
        draft = self.make_draft(parent)
        pages = [self.login(parent).get(reverse("home")), self.client.get(reverse("care:request_detail", args=[draft.pk]))]
        sent = services.respond(services.send_request(draft, parent, caregiver.pk), caregiver, accept=True)
        pages.append(self.client.get(reverse("care:request_detail", args=[sent.pk])))
        for response in pages:
            html = response.content.decode()
            for forbidden in ("<img", "★", "דירוג", "כוכבים", "מסירת הילד", "איסוף מהגן"):
                self.assertNotIn(forbidden, html)


class InstallableAppTests(PilotTestCase):
    def test_manifest_describes_a_hebrew_rtl_standalone_app(self):
        data = self.client.get(reverse("manifest")).json()
        self.assertEqual((data["display"], data["dir"], data["lang"], data["start_url"]), ("standalone", "rtl", "he", "/"))
        for icon in data["icons"]:
            self.assertTrue((settings.BASE_DIR / icon["src"].lstrip("/")).exists(), icon["src"])
        self.assertContains(self.client.get(reverse("home")), 'rel="manifest"')

    def test_service_worker_never_caches_personal_pages(self):
        response = self.client.get(reverse("service_worker"))
        script = response.content.decode()
        self.assertEqual(response["Content-Type"], "application/javascript")
        assets = script.split("const ASSETS = [", 1)[1].split("]", 1)[0]
        self.assertNotIn("/care/", assets)
        self.assertNotIn("/account/", assets)
        self.assertNotIn("/ops/", assets)
        self.assertIn('url.pathname.startsWith("/static/")', script)  # the only responses ever written to the cache
        self.assertEqual(script.count("c.put("), 1)

    def test_offline_page_has_no_personal_content_and_keeps_the_dry_run_notice(self):
        response = self.login(self.make_parent()).get(reverse("offline"))
        self.assertContains(response, "אין חיבור לאינטרנט")
        self.assertContains(response, "ללא העברת ילדים בפועל")
        self.assertNotContains(response, 'class="tabbar"')

    def test_touch_and_layout_rules_stay_in_the_stylesheet(self):
        css = (settings.BASE_DIR / "static" / "css" / "app.css").read_text(encoding="utf-8")
        self.assertIn("--tap: 48px", css)
        self.assertIn("safe-area-inset-bottom", css)
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn("overflow-x: hidden", css)
        self.assertNotIn("@import", css)
        self.assertNotIn('url("http', css)  # fonts are bundled locally, nothing is fetched from outside
