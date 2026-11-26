# Independent security re-check

Carried out by a separate reviewer session working on copies of the code, with its own probes.
The developer's tests and comments were not accepted as evidence. This file records the
reviewer's conclusions; the developer's responses are marked as such.

## Round 1 (2026-11-25) – verdict: NOT cleared

| Original finding | Reviewer's status | Evidence (summary) |
|---|---|---|
| V-01 name rendered as HTML on the map | **Fixed (verified by reading and server responses; not run in a browser)** | No HTML sink for names in `static/js/map.js`; 22 markup payloads rejected by the name fields; markup written directly into the database did not appear raw on 23 pages across all roles. Residual: no Content-Security-Policy; map scripts load from unpkg without integrity hashes. |
| V-02 approved caregiver edits profile | **Partly fixed** | The normal path worked for every review field and edge case tried. But see H-1. |
| V-03 sign-in throttle | **Partly fixed** | Per-visitor limiting worked when the visitor address was resolved correctly. But see H-2. |

### H-1 (High) A caregiver could undo the team's removal of their approval
The profile form saved the whole database row from a copy loaded at the start of the request,
including the review status. A caregiver looping harmless profile saves while an administrator
set "suspended" ended up approved again in 10 of 20 trials over real HTTP (gunicorn, 2 workers),
with the admin page still showing "suspended" as the last decision.

### H-2 (High until the deployment check is done) Sign-in throttle
- If the app sees one shared address for all visitors (wrong proxy setting), 60 failed sign-ins by anyone locked out everybody at that address, administrators included.
- 300 wrong passwords for one administrator from 300 addresses were all checked: no real per-account limit.

### Medium (round 1)
- With the database cache, a counter's lifetime was cut to 5 minutes on its second hit, and counters were evicted at about 300 rows.
- One typo by an administrator during an attack could block their own address for 15 minutes.
- An approval covered whatever the profile said at the moment of the click, not what the reviewer had read.
- Lower: meeting-link check accepted `https://evil.example\@zoom.us/...`; a caregiver profile stayed viewable through a closed request; settings saves could overwrite the emergency stop between two administrators; the container image used an unpinned tool version.

### Confirmed sound by the reviewer (round 1)
Admin-only pages for every role; CSRF; no cross-community or cross-user access to requests, profiles
or concern reports; message threads visible to administrators only through a report, with an audit
entry; no coordinates, e-mail, phone or surname on the caregiver's view; location stored rounded;
demo sign-in blocked in production; unsafe production settings refuse to start; the service worker
caches only static files; Zoom secrets never reach the browser; **the handover gate holds** (code
constant, single mode, database rejects any other mode).

### Not checked by the reviewer
A real browser; PostgreSQL; a real Fly.io deployment; live Zoom, Google Maps and SMTP; dependency
advisories; document upload and retention jobs (read only).

## Developer response to round 1 (not yet verified by the reviewer)
- H-1: profile saves now write only the form's own columns; the review status is read and decided under a row lock in the edit, submit and admin paths; the profile endpoint is rate limited; an approval must carry a fingerprint of the reviewed fields and is refused if the profile changed.
- H-2: fixed-window counters without `cache.incr`; a hard cap of 20 failed sign-ins per account per hour across all addresses, with an exemption for a browser that has signed in to that account before (signed cookie); production refuses to start unless the visitor-address source is stated; the admin dashboard shows the address the server sees, to be compared from two networks.
- Also: settings saves no longer touch the emergency stop; stricter meeting-link check; profile not viewable through a closed request; tool version pinned.

## Round 2 (2026-11-25) – verdict: no High finding remains in the code that the reviewer could find

### H-1 approval undone by a stale save: **Fixed (verified)**
- Same race over real HTTP (gunicorn, 2 workers, the project's SQLite settings): 0 of 30 trials ended approved after the suspension (before: 10 of 20). 4,197 saves succeeded, no "database is locked".
- Overlapping-save variant: 0 of 40.
- Approval is refused with a missing, empty or outdated fingerprint. Profile endpoint throttled (30 accepted of 34).
- Other full-row saves found cannot undo a safety decision.
- Limit: tested on SQLite only. On PostgreSQL the fix relies on row locking that was read but not run.

### H-2 sign-in throttle: **code flaws fixed; one trade-off and one deployment fact remain**
Fixed and verified (memory and database cache): 300 wrong passwords from 300 addresses → 20 checked, 280 refused;
counter lifetime correct; counters survive 800 failed sign-ins; known-device cookie works and could not be forged
or used against another account; 60 bad sign-ins from one address block only that address.

Remaining, rated Medium or lower by the reviewer:
- An attacker can keep one known account locked out of **browsers that have not signed in before** (24 wrong passwords were enough). The command-line emergency stop does not depend on sign-in.
- A stolen known-device cookie removes the per-account cap for 180 days and cannot be revoked (needs access to the administrator's browser; 8 guesses per address still applies).
- Counters are not atomic: a burst of 40 simultaneous attempts got 10–12 checks instead of 8.

Cannot be settled without a deployment:
- Whether the hosting platform overwrites a client-sent `Fly-Client-IP` header, and whether the app is reachable only through the platform's proxy. If not, per-address limits can be bypassed and an attacker could block a chosen victim's address (the per-account cap still held in simulation).

### Must be verified on the deployed site before real participants (reviewer's list)
1. The address shown on the admin dashboard differs when opened from two networks.
2. A request sent with a made-up `Fly-Client-IP` header does not change that address.
3. Each administrator signs in once on the device they will use in an incident.
4. `kill_switch on/off/status` works from the server shell.
5. The cache table exists.

### Smaller items
- Meeting-link validation and "profile through a closed request": fixed for the reviewer's cases.
- New, minor: a link with unusual Unicode characters caused a server error instead of a clean refusal. **Developer response: fixed after round 2, not re-verified by the reviewer.**

### Still open from the original review (not High)
No Content-Security-Policy and no integrity hashes on map scripts (V-11); no second factor for administrators (V-13);
retention gaps (V-07); identity-document storage (V-08, upload is off); most Low findings.
