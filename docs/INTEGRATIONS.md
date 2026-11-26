# Integrations checklist

Secrets go only in environment variables (`.env` locally; your host's secret store in production).
Never commit them and never paste them into chat. The admin dashboard shows which provider is
active and what is missing, without showing any secret.

## 1. Implemented and tested (automated tests, no external service needed)
- List-based discovery with no map provider, including the development notice.
- Fallback to the list when Google is selected but the key is missing, or the map flag is off.
- Map bounds search endpoint, bad-input handling, "no helpers found" state.
- Only the browser map key reaches the page; the server key never does.
- Geocoding result is snapped to a ~1 km grid; provider errors do not break the request form.
- Video: disabled state; admin-entered manual link (https + approved host only); notice and consent
  before joining; join limited to the two participants after acceptance.
- Zoom request construction (token call and caching, host user, `auto_recording: none`, start time,
  join settings), failure and retry, and the `zoom_check` command – all against a **simulated** Zoom.
  Host-only `start_url` is discarded. A meeting counts as created only if Zoom's answer has a meeting id
  and an https join link on an allowed host; the page says so only then. A cached token that Zoom
  rejects (401) is replaced once. When a request closes, its Zoom meeting is deleted at Zoom
  (after the database commit, best effort; failures go to the audit log and never block closing).
- Device location: asked only on tap, rounded to ~1 km in the browser and again on the server;
  denied / unavailable / out-of-area fall back to choosing a neighbourhood. Checked in Chrome with
  permission denied, granted and an out-of-area position.
- Temporary location sharing (flag `location_sharing`, **off by default**; rules in `care/location.py`):
  within an accepted request, one participant asks; a link opens in any mobile browser (no app); only
  the other participant, signed in, can use it; they tick an agreement and tap, and the browser asks for
  permission. One position per tap (no background or continuous collection), rounded to 3 decimals
  (~100 m) in the browser and on the server, latest only. Only the person who asked sees it (not
  administrators). Ends after `LOCATION_SHARE_MINUTES` (60) or at the end of the request window, when
  either person stops, when the request closes, or on emergency stop / flag off; the position is
  deleted then and closed shares are removed with their request by `purge_old_data`. No lookup by phone
  number exists. Fallback: choose a neighbourhood by hand. Separate from the ~1 km search origin.
  Automated tests only; **not yet tried on real phones** (needs HTTPS).
- Console notifications (nothing leaves the machine).

Also checked by hand in a browser: the OpenStreetMap map (`MAPS_PROVIDER=osm`) with markers,
search radius and list toggle at phone and desktop widths.

## 2. Requires credentials / configuration (code written, **not verified against the live service**)

### Google Maps
| Variable | Purpose |
|---|---|
| `MAPS_PROVIDER=google` | Turns it on |
| `GOOGLE_MAPS_BROWSER_KEY` | Maps JavaScript API. Restrict by HTTP referrer to your domain and to that API only. |
| `GOOGLE_MAPS_SERVER_KEY` | Geocoding API (optional address search). Restrict to that API; never exposed to browsers. |
| `GOOGLE_MAPS_MAP_ID` | Optional |

Steps: create a Google Cloud project → enable billing → enable "Maps JavaScript API" (and
"Geocoding API") → create the two restricted keys → set budget alerts.
Needs confirmation: current pricing/free allowance; that your use fits the Maps Platform terms.
Not implemented: routes, travel time, traffic. Distances are straight-line and labelled as such.

### Zoom introductions (code complete; **not verified against a live Zoom account** – no credentials were available)
Facts about Zoom below were checked against developers.zoom.us on 2026-11-25.

**What the app does when configured:** when a parent asks for an introduction, the server creates one
15-minute meeting on your Zoom account (never recorded, with a Zoom-generated passcode), stores only the
join link, and shows it to the two participants after a privacy notice. If Zoom fails, the parent sees
"try again" and an administrator can still paste a link by hand. Nothing is ever invented.

**Least-privilege setup (about 10 minutes, done by the Zoom account owner or admin):**
1. In Zoom: User Management → Roles → your role → Role Settings → Advanced features → tick View and Edit for
   "Server-to-Server OAuth app".
2. Go to marketplace.zoom.us → Develop → Build App → **Server-to-Server OAuth** → create.
3. Scopes: `meeting:write:meeting:admin` (older apps: `meeting:write:admin`), and
   `meeting:read:list_meetings:admin` (classic: `meeting:read:admin`), which lets the app check whether a meeting
   was created after a timeout before trying again. Without it, a timeout is handed to the pilot team instead.
   Recommended, for the self-test and for deleting a meeting when its request closes: `meeting:delete:meeting:admin`
   (without it the meeting stays at Zoom; the audit log shows `video.zoom_delete_failed`).
4. Fill in the required app information and press **Activate**.
5. Copy Account ID, Client ID and Client Secret into `.env` on the server (never into chat or Git):
   ```
   VIDEO_PROVIDER=zoom
   ZOOM_ACCOUNT_ID=...
   ZOOM_CLIENT_ID=...
   ZOOM_CLIENT_SECRET=...
   ZOOM_HOST_USER=the-email-of-the-zoom-user-who-hosts@example.org
   ```
6. In that host user's Zoom settings, make sure "Waiting Room" and "Only authenticated users can join" are
   not locked on, or the two participants will not be able to start without you. (Or set
   `ZOOM_HOST_MUST_START=true` and be present to admit them.)

**Verified so far:** from this computer the app reaches Zoom's token server and handles a rejection
(deliberately invalid credentials → HTTP 400 → a clear hint). Nothing beyond that is verified.
Do not treat Zoom as working until a test meeting has been created and joined by two people.

**Verify it yourself:**
```
uv run python manage.py zoom_check                        # step 1: are the credentials accepted?
uv run python manage.py zoom_check --create-test-meeting  # step 2: creates one real meeting, then deletes it
uv run python manage.py zoom_check --create-test-meeting --keep   # keeps it so you can open the link on two devices
```
Each failure prints which setting to fix. Then run the in-app test in README ("Test a real Zoom introduction").

**Limits and unknowns:**
- 100 meeting create/update requests per host user per day.
- One host user may not be able to run overlapping meetings; introductions at the same time may collide.
  Not verified. Use manual links or a second host if this happens.
- Could not be verified: whether your subscription plan allows this app type (Zoom's documentation lists
  only "a Zoom account").
- Meetings are deleted at Zoom when the request closes (cancelled, completed, expired), not right after
  the call; this needs the delete scope above. Not verified against live Zoom.
- **Duplicate meetings after a timeout.** Zoom has no idempotency key for creating meetings (checked in Zoom's
  developer docs, 2026-11-26). The app records each attempt before calling Zoom and puts a reference
  (`ref <12 hex characters>`) in the meeting topic. If the outcome is unknown (timeout, connection lost after
  sending, 5xx, or a "success" answer without a usable meeting), the attempt is marked unconfirmed. A retry
  is allowed only after 30 seconds and first searches the host user's meetings for that reference; a meeting found
  there is used, and extra copies are deleted. A new meeting is created only when Zoom's list says none exists.
  If the list cannot be read, nothing is created: the page says so, and administrators see the reference so they
  can look for the meeting in Zoom before pasting a link. One attempt at a time per request; an attempt left
  "in progress" for 2 minutes is treated as unconfirmed. Remaining gap: if Zoom's list lags more than 30 s behind
  a creation, a duplicate is still possible (it would then be visible in Zoom under the same reference).
- **Access tokens** are kept only in each server process's memory (never in the database cache, files, logs, pages,
  error messages or the audit log). Each process gets its own token; Zoom keeps earlier tokens valid when a new one is
  issued (not on ZoomGov). Restarting the app discards them.

### E-mail
`NOTIFICATION_PROVIDER=email` plus `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`,
`EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`. Send a test message to yourself before inviting anyone.

## 3. Requires external provider approval / not built
- SMS or WhatsApp notifications and phone-number verification (no provider chosen).
- Any identity-verification or background-check provider. None is integrated or claimed.
- OpenStreetMap public tiles are suitable for light pilot use only; heavier use needs a tile provider.

## 4. Requires legal / safety / insurance review
- Storing identity documents (`document_upload` flag, off by default).
- Consent wording; privacy notice; data retention period; where data is hosted.
- What "approved for pilot discovery" must involve, and whether police-certificate rules apply.
- Video calls between adults who have not met; recording policy.
- Everything about real handovers (see LIMITATIONS.md).
