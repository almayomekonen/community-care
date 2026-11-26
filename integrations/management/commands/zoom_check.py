"""Check the Zoom connection from the command line, step by step, without printing any secret."""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from integrations.http import ProviderError
from integrations.video import ZoomServerToServerProvider, get_video_provider, video_status

HINTS = {
    400: "Zoom rejected the request. Check ZOOM_ACCOUNT_ID, and that the app is ACTIVATED in the Zoom App Marketplace.",
    401: "Zoom rejected the credentials. Check ZOOM_CLIENT_ID and ZOOM_CLIENT_SECRET.",
    403: "The app lacks permission. Add the scope meeting:write:meeting:admin (or classic meeting:write:admin) and re-activate the app.",
    404: "Zoom does not know this host user. ZOOM_HOST_USER must be the e-mail or user id of a user on this Zoom account.",
    429: "Zoom rate limit reached (100 meeting create/update requests per host per day). Try again later.",
}


class Command(BaseCommand):
    help = "Verify Zoom Server-to-Server OAuth settings. With --create-test-meeting, creates one real meeting and then deletes it."

    def add_arguments(self, parser):
        parser.add_argument("--create-test-meeting", action="store_true", help="Create a real 15-minute test meeting, print its join link, then try to delete it.")
        parser.add_argument("--keep", action="store_true", help="Do not delete the test meeting (so you can open the link and try it).")

    def fail(self, step: str, exc: ProviderError) -> None:
        self.stdout.write(self.style.ERROR(f"FAILED at: {step} ({exc})"))
        hint = HINTS.get(getattr(exc, "status", None))
        if hint:
            self.stdout.write("  " + hint)

    def handle(self, *args, **options):
        status = video_status()
        self.stdout.write(f"VIDEO_PROVIDER requested: {status['requested']} | active: {status['active']}")
        if status["problem"]:
            self.stdout.write(self.style.ERROR(status["problem"]))
        provider = get_video_provider()
        if not isinstance(provider, ZoomServerToServerProvider):
            self.stdout.write("Zoom is not active, so the app uses manually pasted links. Set VIDEO_PROVIDER=zoom and the four ZOOM_* values in .env.")
            return
        self.stdout.write(f"Host user configured: {'yes' if settings.ZOOM_HOST_USER else 'no'} | host must start: {settings.ZOOM_HOST_MUST_START}")
        try:
            provider._access_token()
        except ProviderError as exc:
            return self.fail("getting an access token", exc)
        self.stdout.write(self.style.SUCCESS("1. Access token received (credentials and account id are accepted)."))
        if not options["create_test_meeting"]:
            self.stdout.write("Not creating a meeting. Run again with --create-test-meeting to verify the scope and host user.")
            return
        try:
            info = provider.create_meeting("Pilot connection test", settings.INTRO_CALL_MINUTES, timezone.now() + timedelta(hours=1))
        except ProviderError as exc:
            return self.fail("creating a meeting", exc)
        self.stdout.write(self.style.SUCCESS(f"2. Meeting created (id {info.external_id}). Join link: {info.join_url}"))
        try:
            seen = any(m.external_id == info.external_id for m in provider.find_meetings("Pilot connection test"))
            self.stdout.write(self.style.SUCCESS("2b. Meeting list readable: unconfirmed creations can be checked before a retry.") if seen
                              else "2b. Meeting list readable, but the new meeting is not listed yet (Zoom may take a moment).")
        except ProviderError as exc:
            self.stdout.write(f"2b. Cannot read the meeting list ({exc}). Add the scope meeting:read:list_meetings:admin (classic: meeting:read:admin); "
                              "without it, a Zoom timeout cannot be checked and the app asks the pilot team to add the link by hand.")
        if options["keep"]:
            self.stdout.write("Kept. Open the link on two devices to try the call, then delete the meeting in Zoom.")
            return
        try:
            provider.delete_meeting(info.external_id)
            self.stdout.write(self.style.SUCCESS("3. Test meeting deleted."))
        except ProviderError as exc:
            self.stdout.write(f"3. Could not delete the test meeting ({exc}). This needs the optional delete scope; delete it by hand in Zoom.")
