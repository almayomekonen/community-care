# Architecture note

## Shape

One Django 6 project (Python 3.14), server-rendered HTML, one relational database. No separate
frontend app, no microservices, no background workers. The only JavaScript is the optional map.

```
Browser (Hebrew, RTL, mobile-first)
   │  HTML forms + one small map script
Django app ── accounts · pilot · care · ops
   │              └── integrations/  (MapsProvider · VideoMeetingProvider · NotificationProvider)
Database (SQLite locally; PostgreSQL via DATABASE_URL)   +   private folder for documents
```

## Decisions and why

| Decision | Reason |
|---|---|
| Django, server-rendered | Built-in auth, CSRF, password hashing, migrations. One codebase is easier to review for a child-safety product. |
| Rules live in `services.py`, not in views | Every rule (eligibility, state changes, permissions) is enforced on the server and tested directly; pages only call services. |
| Explicit state machines | `care.services.TRANSITIONS` (requests) and `accounts.services.ADMIN_TRANSITIONS` (verification) list every allowed move; anything else is refused. |
| Dry-run is the only mode | `CareRequest.mode` has one value, enforced by a database constraint. `REAL_HANDOVER_ENABLED = False` is a code constant with no environment or admin override. |
| No child records, no addresses | Requests hold only: number of children, age bands, optional general note. Location is a named neighbourhood (`Area`). A test fails if a model gains an address/child field. |
| Approximate map points | Marker = neighbourhood centre snapped to a ~1 km grid plus a fixed offset derived from the account number (so markers do not stack). It is never a real position. |
| Discovery is explainable and neutral | Results show the reasons they appear. Ranking is by straight-line distance only. |
| Custom admin area, not Django's built-in admin | The built-in admin can edit any record without the audit trail. `ops/` exposes only audited actions. No impersonation feature exists. |
| Kill switch + feature flags in the database | An administrator can stop discovery/new requests immediately without a deploy. |
| Hebrew strings wrapped in gettext | Source language is Hebrew; add a language by adding a catalogue under `locale/` and extending `LANGUAGES`. |
| Standard library HTTP for providers | Fewer dependencies to audit; `integrations/http.py` is the single outbound-call point (HTTPS only). |

## Front end (mobile-first app shell)

- No UI framework: one stylesheet (`static/css/app.css`) holds the design system (colour, type,
  spacing, buttons, inputs, cards, status badges, empty/loading/error states), using logical CSS
  properties so right-to-left and left-to-right both work. The Rubik font is bundled locally.
- `templates/base.html` is the shell for top-level screens: app bar, the permanent dry-run strip,
  and a bottom tab bar per role (a side rail from 900 px). `templates/sub.html` is for sub-screens:
  back button, no tab bar, optional sticky action bar.
- `static/js/app.js` adds loading states, double-submit protection, time presets, confirmations.
  Every screen still works without JavaScript except the map.
- Installable (PWA): `/manifest.webmanifest` and `/sw.js`. The service worker caches static files
  and an offline screen only. Pages with personal data are never cached.

## Who can see what

| Viewer | Sees |
|---|---|
| Parent (verified, consented, active group member) | Approved, available caregivers **in their group**: first name + last initial, neighbourhood, self-reported years of experience, straight-line distance. |
| Caregiver | Only requests sent to them: parent first name + last initial, neighbourhood, time window, number of children, age bands, general note. |
| Coordinator | Members of their own group: display name, role, membership status. Can create single-use invitations. |
| Administrator | Everything needed to run the pilot, including contact details and documents. Message threads are not shown. Document views and exports are audited. |

## Data model (main tables)

`User` (role) · `ParentProfile` · `CaregiverProfile` (verification status) · `VerificationReview` ·
`VerificationDocument` · `Area` · `PilotGroup` · `Membership` · `Invitation` · `ConsentRecord` ·
`FeatureFlag` · `PilotConfiguration` (kill switch) · `AuditEvent` · `AvailabilityWindow` ·
`CareRequest` · `RequestStatusHistory` · `RequestMessage` · `VideoMeeting`

## Time

Stored in UTC; entered and shown in `Asia/Jerusalem`. Availability must cover the whole requested
window. Tests cover the daylight-saving change.

## Production notes (not done in this build)

- Use PostgreSQL (`DATABASE_URL`) and install a PostgreSQL driver (`uv add "psycopg[binary]"`).
- Put the app behind HTTPS. With `DEBUG=false` secure cookies, HTTPS redirect and HSTS switch on.
- Rate limiting uses a per-process cache and the direct client IP. With several processes or a
  proxy, configure a shared cache and trusted proxy headers.
- Schedule `expire_requests` (every few minutes) and `purge_old_data` (daily).
- `PRIVATE_STORAGE_ROOT` must be outside any web-served folder, encrypted at rest, and backed up.
- No Content-Security-Policy header is set yet.
