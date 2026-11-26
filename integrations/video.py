"""VideoMeetingProvider boundary: disabled, manual link, or Zoom Server-to-Server OAuth."""

from __future__ import annotations

import base64
import hashlib
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote, urlencode, urlparse

from django.conf import settings
from django.views.decorators.debug import sensitive_variables

from .http import ProviderError, request_json

# Zoom access tokens, per server process, in memory only: {key: (token, expires_at_monotonic)}.
_TOKENS: dict[str, tuple[str, float]] = {}
_TOKEN_LOCK = threading.Lock()
MAX_LIST_PAGES = 5


def forget_all_tokens() -> None:
    """Drop every held Zoom token (tests, and after credentials are rotated)."""
    with _TOKEN_LOCK:
        _TOKENS.clear()


@dataclass(frozen=True)
class MeetingInfo:
    join_url: str
    external_id: str = ""


def validate_meeting_link(url: str) -> str:
    """Accept only https links on an allow-listed host (default: zoom.us and subdomains)."""
    url = url.strip()
    if not url.isprintable() or any(ch in url for ch in "\\ \t") or len(url) > 500:
        raise ProviderError("Meeting link contains characters that are not allowed.")
    try:
        parsed = urlparse(url)
        parsed.hostname, parsed.port  # noqa: B018 - force full parsing; odd characters raise ValueError here
    except ValueError:
        raise ProviderError("Meeting link is not a valid address.") from None
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ProviderError("Meeting link must not contain sign-in details.")
    host = (parsed.hostname or "").lower()
    allowed = [h.lower() for h in settings.VIDEO_ALLOWED_LINK_HOSTS]
    if parsed.scheme != "https" or not any(host == h or host.endswith("." + h) for h in allowed):
        raise ProviderError("Meeting link must be an https link on an approved video host.")
    return parsed.geturl()


class VideoMeetingProvider:
    name = "disabled"
    can_create_automatically = False
    accepts_manual_link = False

    def create_meeting(self, topic: str, duration_minutes: int = 15, start_time=None) -> MeetingInfo:
        raise ProviderError("Video meetings are not configured.")


class ManualLinkProvider(VideoMeetingProvider):
    """An administrator pastes a meeting link they created themselves. Nothing is fabricated."""

    name = "manual"
    accepts_manual_link = True


class ZoomServerToServerProvider(VideoMeetingProvider):
    """Creates meetings on one Zoom account. Secrets stay on the server; no recording."""

    name = "zoom"
    can_create_automatically = True
    accepts_manual_link = True
    TOKEN_URL = "https://zoom.us/oauth/token"
    API_BASE = "https://api.zoom.us/v2"

    def __init__(self, account_id: str, client_id: str, client_secret: str, host_user: str):
        self.account_id, self.client_id, self.client_secret, self.host_user = account_id, client_id, client_secret, host_user

    def _token_key(self) -> str:
        return hashlib.sha256(f"{self.account_id}:{self.client_id}".encode()).hexdigest()[:16]

    @sensitive_variables()
    def _access_token(self) -> str:
        """Account-level token (valid ~1 hour, no refresh token).

        Kept ONLY in this server process's memory: never in the database cache, a file, a log, a page or
        the audit log. Each process fetches its own; Zoom keeps earlier tokens valid when a new one is
        issued (multiple access tokens for Server-to-Server apps; not available on ZoomGov).
        """
        key = self._token_key()
        with _TOKEN_LOCK:
            entry = _TOKENS.get(key)
            if entry and entry[1] > time.monotonic():
                return entry[0]
        basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        query = urlencode({"grant_type": "account_credentials", "account_id": self.account_id})
        payload = request_json("POST", f"{self.TOKEN_URL}?{query}", headers={"Authorization": f"Basic {basic}"})
        token = payload.get("access_token")
        if not token or not isinstance(token, str):
            raise ProviderError("Zoom did not return an access token.")
        with _TOKEN_LOCK:
            _TOKENS[key] = (token, time.monotonic() + max(60, int(payload.get("expires_in", 3600) or 3600) - 300))
        return token

    def _forget_token(self) -> None:
        with _TOKEN_LOCK:
            _TOKENS.pop(self._token_key(), None)

    @sensitive_variables()
    def _api(self, method: str, path: str, body: dict | None = None) -> dict:
        """Call the Zoom API. If Zoom rejects a held token (revoked or rotated credentials), fetch a new one once."""
        for attempt in (1, 2):
            token = self._access_token()  # a rejected token request (wrong credentials) is not retried
            try:
                return request_json(method, f"{self.API_BASE}{path}", headers={"Authorization": f"Bearer {token}"}, body=body)
            except ProviderError as exc:
                if exc.status == 401 and attempt == 1:
                    self._forget_token()
                    continue
                raise
        raise ProviderError("Zoom rejected the access token.")  # not reached

    def delete_meeting(self, external_id: str) -> None:
        """Remove a meeting at Zoom. Needs the meeting delete scope; used by the setup check and clean-up."""
        self._api("DELETE", f"/meetings/{quote(str(external_id), safe='')}")

    def find_meetings(self, marker: str) -> list[MeetingInfo]:
        """Meetings on the host user whose topic contains ``marker`` (used to find a meeting whose creation
        was not confirmed). Zoom has no idempotency key for creating meetings, so this lookup is the only
        way to know. Needs the scope meeting:read:list_meetings:admin. Raises if it cannot check everything.
        """
        found, page_token = [], ""
        for _ in range(MAX_LIST_PAGES):
            query = {"type": "scheduled", "page_size": 300, **({"next_page_token": page_token} if page_token else {})}
            payload = self._api("GET", f"/users/{quote(self.host_user, safe='')}/meetings?{urlencode(query)}")
            for item in payload.get("meetings") or []:
                if marker not in str(item.get("topic", "")) or not item.get("id"):
                    continue
                join_url = item.get("join_url") or self._api("GET", f"/meetings/{quote(str(item['id']), safe='')}").get("join_url")
                found.append(MeetingInfo(join_url=validate_meeting_link(str(join_url or "")), external_id=str(item["id"])))
            page_token = payload.get("next_page_token") or ""
            if not page_token:
                return found
        raise ProviderError("Too many meetings on the Zoom host user to check them all.")

    def _meeting_settings(self) -> dict:
        """Never recorded. By default the two participants can start without the pilot's Zoom host
        being present (otherwise every introduction would need an administrator online). Set
        ZOOM_HOST_MUST_START=true to keep a waiting room that only the host can open."""
        host_required = settings.ZOOM_HOST_MUST_START
        return {
            "auto_recording": "none",
            "waiting_room": host_required,
            "join_before_host": not host_required,
            "jbh_time": 0,
            "participant_video": True,
            "host_video": False,
            "mute_upon_entry": False,
        }

    def create_meeting(self, topic: str, duration_minutes: int = 15, start_time=None) -> MeetingInfo:
        body = {
            "topic": topic[:200],
            "type": 2,
            "duration": duration_minutes,
            "timezone": settings.TIME_ZONE,
            "default_password": True,
            "settings": self._meeting_settings(),
        }
        if start_time is not None:  # Zoom expects local time in the given timezone, without an offset
            from django.utils import timezone

            body["start_time"] = timezone.localtime(start_time).strftime("%Y-%m-%dT%H:%M:%S")
        payload = self._api("POST", f"/users/{quote(self.host_user, safe='')}/meetings", body=body)
        # A meeting counts as created only when Zoom confirms it: a meeting id AND a valid join link.
        meeting_id, join_url = payload.get("id"), payload.get("join_url")
        # Zoom answered "success" but not with a usable meeting: something may exist at Zoom, so the
        # outcome is unknown, not a clean failure (a retry must check before creating again).
        if not meeting_id or not join_url:
            raise ProviderError("Zoom did not confirm the meeting (no meeting id or join link in its answer).", uncertain=True)
        try:
            join_url = validate_meeting_link(str(join_url))
        except ProviderError:
            raise ProviderError("Zoom returned a join link on an unexpected host.", uncertain=True) from None
        # start_url (host-only) is deliberately discarded.
        return MeetingInfo(join_url=join_url, external_id=str(meeting_id))


_ZOOM_SETTINGS = ("ZOOM_ACCOUNT_ID", "ZOOM_CLIENT_ID", "ZOOM_CLIENT_SECRET", "ZOOM_HOST_USER")


def get_video_provider() -> VideoMeetingProvider:
    choice = settings.VIDEO_PROVIDER
    if choice == "zoom":
        if all(getattr(settings, name) for name in _ZOOM_SETTINGS):
            return ZoomServerToServerProvider(
                settings.ZOOM_ACCOUNT_ID, settings.ZOOM_CLIENT_ID, settings.ZOOM_CLIENT_SECRET, settings.ZOOM_HOST_USER
            )
        return ManualLinkProvider()  # safe fallback: never invent a meeting
    if choice == "manual":
        return ManualLinkProvider()
    return VideoMeetingProvider()


def video_status() -> dict:
    choice = settings.VIDEO_PROVIDER
    provider = get_video_provider()
    missing = [name for name in _ZOOM_SETTINGS if not getattr(settings, name)] if choice == "zoom" else []
    problem = ""
    if missing:
        problem = "Zoom is selected but these settings are missing: " + ", ".join(missing) + ". Using manual links."
    elif choice not in {"disabled", "manual", "zoom"}:
        problem = "Unknown VIDEO_PROVIDER value; video is disabled."
    return {"requested": choice, "active": provider.name, "problem": problem}
