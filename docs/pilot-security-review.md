# Pilot security and backend QA review

**Reviewed:** the repository as it stood on 2026-11-25 at about 21:52 (Asia/Jerusalem), after the implementation session had stopped writing files for four minutes.
**Reviewer role:** application security and backend QA. Read-only: no code, schema, configuration or existing document was changed. This file is the only thing added.

## Bottom line

This review does **not** conclude that the system is secure, and it says nothing about whether the pilot is legally permitted. It found no way for an ordinary parent, caregiver or coordinator to reach admin functions, another user's requests, or verification documents. It did find 3 high, 11 medium and 10 low severity issues that are confirmed in the code.

Three should be fixed before real people are invited:

1. A caregiver's display name is written into the page as HTML by the OpenStreetMap view, which lets an approved caregiver run script in a parent's session (V-01).
2. An approved caregiver can change their name and profile and stay approved (V-02).
3. Login throttling is one shared counter per network address. Behind a reverse proxy, ten bad logins from anyone lock every user out for 15 minutes, including the administrators who would need to reach the kill switch (V-03).

The build is dry-run only. Several findings (notably V-06, V-07, V-13) matter little while no child is handed over and would become serious the moment real handovers are considered.

## What was and was not checked

| Checked | How |
|---|---|
| All Python, templates, the map script, settings, `.env.example`, management commands, the four short docs and the README | Read in full |
| The existing test suite | Ran it: 104 tests pass |
| 26 suspected weaknesses | Wrote throwaway probe tests outside the repository and ran them against an in-memory database. Every item marked "Verified by probe" below passed, meaning the weakness is present |
| Leaflet tooltip behaviour (V-01) | Read the Leaflet 1.9.4 source: string tooltip content is assigned to `innerHTML` |

| Not checked | Why |
|---|---|
| Any exploit in a real browser | No browser session was used. V-01 is confirmed by reading both sides of the code, not by firing it |
| Zoom, Google Maps and real e-mail against the live services | No credentials exist; the project's own docs say the same |
| A production deployment, hosting, backups, proxy, TLS | None exists yet |
| Behaviour on PostgreSQL and under concurrent load | Only SQLite is installed; tests run on SQLite |
| `docs/pilot-ux-spec.md` (112 KB) | Headings only. It was not compared line by line with the code |
| Known vulnerabilities in Django 6.1.3 | No advisory lookup was run |
| Git history for leaked secrets | The folder is not a git repository |
| The contents of the local `.env` | Only which keys are set was inspected. It has `DEBUG=true`, a 64-character secret key that is not the placeholder, and no Zoom, Google or e-mail credentials |

Severity scale: **High** = fix before inviting real participants. **Medium** = fix before or early in the pilot, or accept in writing. **Low** = hardening.

---

## Part A: Verified issues

### Summary

| ID | Severity | Issue |
|---|---|---|
| V-01 | High | Caregiver name rendered as HTML in the OpenStreetMap tooltip (stored XSS) |
| V-02 | High | Approved caregiver can change name and profile without losing approval |
| V-03 | High | Login throttle is a shared per-address counter with no per-account lockout |
| V-04 | Medium | Kill switch leaves messaging, completion and accepted requests running |
| V-05 | Medium | Removal from a group, group deactivation and consent-version change do not close open requests |
| V-06 | Medium | Messaging opens before acceptance; no cap on parallel requests; no block or report |
| V-07 | Medium | Retention job skips drafts, never-closed requests, documents, audit rows and dormant accounts |
| V-08 | Medium | Identity documents are kept indefinitely on local disk (applies once the upload flag is on) |
| V-09 | Medium | Verification codes are written to the server log by default, with a silent fallback |
| V-10 | Medium | Unsafe defaults: `DEBUG=true` in the example file, placeholder secret accepted, demo admin with a published password |
| V-11 | Medium | Third-party scripts loaded from a CDN without integrity checks; no Content-Security-Policy |
| V-12 | Medium | The other party is not notified when a request is cancelled by suspension, loss of approval, consent withdrawal or deletion |
| V-13 | Medium | Administrator accounts: no second factor, 7-day sessions, one admin can suspend all others, reading contact details is not logged |
| V-14 | Medium | Approval needs no note and no second reviewer |
| V-15 | Low | Audit log can be bulk-edited or deleted; no copy is kept elsewhere |
| V-16 | Low | Kill switch fails open in two edge cases; no command-line way to set it |
| V-17 | Low | Every active group name is shown to any signed-up user |
| V-18 | Low | Meeting-link check accepts malformed and non-meeting Zoom URLs |
| V-19 | Low | Zoom meetings are never deleted; the stored join link contains the passcode |
| V-20 | Low | Suspended or locked-out users cannot withdraw consent or delete their account |
| V-21 | Low | Deleting an account and re-registering erases verification history |
| V-22 | Low | Coordinators see administrator-created multi-use invitation codes |
| V-23 | Low | Sign-up reveals whether an address is registered; addresses can be squatted |
| V-24 | Low | Deployment hardening gaps in settings |

---

### V-01 Caregiver name rendered as HTML in the map tooltip
- **Severity:** High
- **Area:** [static/js/map.js:62](../static/js/map.js#L62) (`m.bindTooltip(label(c))`), name source [accounts/forms.py:56-76](../accounts/forms.py#L56-L76), payload [care/views.py:106-118](../care/views.py#L106-L118)
- **Evidence:** Leaflet assigns string tooltip content to `innerHTML`. `label(c)` is the caregiver's first name plus last initial. The name field accepts any 60 characters. A probe set a first name of `<img src=x onerror=alert(1)>` through the normal profile form and confirmed it reaches the JSON payload unchanged. The server-rendered list and the Google adapter are not affected (auto-escaped / `title` attribute). Not executed in a browser.
- **Risk scenario:** With `MAPS_PROVIDER=osm` and the map flag on, an approved caregiver renames themselves (possible after approval, see V-02). When a parent in the same group hovers the marker, the script runs in the parent's logged-in session. It can read the parent's requests and messages, send requests and messages as the parent, or cancel requests. There is no Content-Security-Policy to limit it.
- **Recommendation:** Build the tooltip from a DOM node with `textContent`, or escape the string. Restrict name fields to letters, spaces, hyphens and apostrophes on the server. Add a Content-Security-Policy (V-11). Add a test that a name containing markup never reaches a script sink.

### V-02 Approved caregiver can change name and profile without losing approval
- **Severity:** High
- **Area:** [accounts/forms.py:70-76](../accounts/forms.py#L70-L76), [accounts/views.py:135-145](../accounts/views.py#L135-L145)
- **Evidence:** Verified by probe. An approved caregiver posted a new first name, last name and experience text; the status stayed `approved` and they remained in discovery under the new name.
- **Risk scenario:** The team checks "Dana L." outside the app and approves the account. The account holder, or someone they hand the login to, changes the name to anything. Parents now see a different person carrying the "approved" badge. The approval is attached to a login, not to the identity that was reviewed.
- **Recommendation:** After approval, lock the name fields, or move the profile to "needs review" and out of discovery when name, area or experience text changes. Record the old and new values in the review history.

### V-03 Login throttle is a shared per-address counter with no per-account lockout
- **Severity:** High
- **Area:** [accounts/ratelimit.py:17-18](../accounts/ratelimit.py#L17-L18) and [:40](../accounts/ratelimit.py#L40), [accounts/views.py:97](../accounts/views.py#L97), [config/settings.py:112](../config/settings.py#L112)
- **Evidence:** Verified by probe. Ten failed logins sharing one `REMOTE_ADDR` (with different `X-Forwarded-For` values) made an administrator's correct password return 429. Separately, 60 wrong passwords for the administrator from 60 addresses were all accepted for checking. The counter lives in a per-process memory cache.
- **Risk scenario (availability):** Production sits behind a reverse proxy, so every visitor has the proxy's address. Anyone on the internet sends ten bad logins every 15 minutes and nobody can sign in, including an administrator trying to reach the kill switch during an incident. Sign-up is capped the same way at ten per hour for the whole pilot.
- **Risk scenario (guessing):** Without a proxy, an attacker rotating addresses is never slowed down on a single account. With several server processes the limit multiplies and it resets on restart.
- **Recommendation:** Key the login limit on the account e-mail as well as the client address. Take the client address from the proxy header only when a trusted proxy is configured. Use a shared cache in production. Give administrators a kill-switch path that does not depend on the public login form (V-16).

### V-04 Kill switch leaves messaging, completion and accepted requests running
- **Severity:** Medium
- **Area:** [care/services.py:279](../care/services.py#L279) (`post_message`), [:234](../care/services.py#L234) (`complete_dry_run`), [pilot/services.py:47-69](../pilot/services.py#L47-L69)
- **Evidence:** Verified by probe. With the switch on, both participants could still post messages on an accepted request and mark it completed. The existing tests confirm the switch does block discovery, new drafts, sending, accepting, video creation and the video join page.
- **Risk scenario:** The team activates the switch because of a concern about a participant. That participant keeps an open message channel to every parent or caregiver they have a sent or accepted request with. Accepted requests stay accepted; any Zoom link already opened still works at Zoom. Sign-up, joining groups and document upload also continue.
- **Recommendation:** Decide and document what the switch means. At minimum block messaging while it is on, and state on the dashboard what is still running. Consider an option to cancel all open requests when it is activated. Extend the kill-switch test to cover messages and completion.

### V-05 Removal from a group, group deactivation and consent-version change do not close open requests
- **Severity:** Medium
- **Area:** [pilot/services.py:156](../pilot/services.py#L156) (`set_membership_status`), [ops/views.py:201-204](../ops/views.py#L201-L204) (group toggle), [care/services.py:49](../care/services.py#L49) and [:208](../care/services.py#L208)
- **Evidence:** Verified by probe, four cases. (1) A caregiver removed from the request's group, but active in another group, accepted the request. `participant_block_reason` checks for membership of any group, not this one. (2) After both parties were removed from the group, the accepted request stayed open and both could message. (3) Deactivating the group left its accepted request open. (4) Changing the consent version left an accepted request open with messaging.
- **Risk scenario:** An administrator removes someone from a kindergarten group because of a concern, without suspending the account. The person keeps their contacts in that group and can still accept a pending request from one of its parents.
- **Recommendation:** When a membership becomes "removed" or a group is deactivated, cancel that user's open requests in that group, as suspension already does. In `respond`, require that the caregiver is an active member of `req.group`. Decide what a consent-version change does to accepted requests.

### V-06 Messaging opens before acceptance; no cap on parallel requests; no block or report
- **Severity:** Medium
- **Area:** [care/services.py:283](../care/services.py#L283), [care/views.py:82-102](../care/views.py#L82-L102); "report a concern" and blocking are listed as not built in [LIMITATIONS.md](LIMITATIONS.md)
- **Evidence:** Verified by probe. Both parties exchanged messages while a request was only "sent". One parent held five requests for the same window with five caregivers at once, and all five were accepted.
- **Risk scenario:** A parent can message any discoverable caregiver in their group simply by sending a request, and can send again after each decline. The caregiver has no way to block or report inside the app, and administrators cannot read threads. In the other direction, a caregiver can message the parent before committing to anything. The only brake is 20 new requests and 60 actions per hour, held in the per-process cache.
- **Recommendation:** Allow messages only after acceptance, or allow one fixed-form pre-acceptance question. Cap open requests per parent per time window. Build report and block before real participants join, and decide whether administrators get audited access to a reported thread.

### V-07 Retention job skips drafts, never-closed requests, documents, audit rows and dormant accounts
- **Severity:** Medium
- **Area:** [care/management/commands/purge_old_data.py:20](../care/management/commands/purge_old_data.py#L20), [care/services.py:243](../care/services.py#L243)
- **Evidence:** Verified by probe. The purge selects on `closed_at`. A 900-day-old draft and a 900-day-old accepted request with a message both survived it. Nothing moves an accepted request to a closed state after its time window passes: a probe showed one still accepted, and still accepting messages, a month after its window. By reading: the command does not touch verification documents, review notes, audit events, consent records, used e-mail codes, unverified accounts or pending memberships. Nothing schedules it.
- **Risk scenario:** Free-text "requirements" on abandoned drafts and message threads on never-completed requests are kept indefinitely, while the dashboard shows a retention period that suggests otherwise. These are the fields most likely to contain details about a child despite the on-screen warnings.
- **Recommendation:** Auto-close accepted requests some hours after `end`. Purge drafts by `created_at`. Give every personal-data table a stated retention rule and cover each in the command. Schedule it and alert when it has not run. State the audit-log retention period separately.

### V-08 Identity documents are kept indefinitely on local disk
- **Severity:** Medium (the `document_upload` flag is off by default; this applies when it is turned on)
- **Area:** [accounts/models.py](../accounts/models.py) (`PrivateStorage`, `VerificationDocument`), [accounts/forms.py:109-128](../accounts/forms.py#L109-L128), [config/settings.py:93](../config/settings.py#L93)
- **Evidence:** By reading. Files are removed only when an administrator deletes one or the caregiver deletes their whole account. A rejected caregiver's documents stay. The default folder is `private_storage/` inside the project directory, unencrypted, with default file permissions. The type check is extension plus the first four bytes. There is no malware scan and no total upload size limit in the application (the 5 MB check runs after the upload has been received). A caregiver cannot view or remove their own documents.
- **What works (covered by existing tests):** uploads are off by default, stored outside static files with no public URL, readable only by an administrator, served as a download with `no-store`, and each view is audited.
- **Risk scenario:** Identity documents of people who were rejected months ago sit on the application server's disk and in its backups. A crafted PDF that passes the four-byte check is opened by an administrator on their own computer.
- **Recommendation:** Delete documents automatically a fixed number of days after a decision. Require an absolute storage path outside the application directory when `DEBUG` is off, with restrictive permissions and encryption at rest. Cap request body size at the proxy. Let caregivers delete their own uploads. Consider not storing documents at all and recording only "document seen on date by reviewer". Do not turn the flag on before the privacy review that [LIMITATIONS.md](LIMITATIONS.md) already requires.

### V-09 Verification codes are written to the server log by default
- **Severity:** Medium
- **Area:** [integrations/notifications.py:18](../integrations/notifications.py#L18) and [:32](../integrations/notifications.py#L32), [config/settings.py:135-144](../config/settings.py#L135-L144)
- **Evidence:** Verified by probe. With `DEBUG` off, `NOTIFICATION_PROVIDER=email` and no `EMAIL_HOST`, the six-digit code was logged and nothing was sent. The console provider is also the default when the variable is unset. The administrator dashboard does show which provider is active.
- **Risk scenario:** Production starts with e-mail misconfigured. Nobody receives a code, and anyone with log access can verify any account's e-mail address. Codes persist in whatever stores the logs.
- **Recommendation:** Refuse to start when `DEBUG` is off and the provider resolves to console. Never log the message body outside `DEBUG`.
- **Note:** all other notification texts are generic ("sign in for details") and carry no names or request details. That is good and should be kept.

### V-10 Unsafe defaults in the example environment and demo seeding
- **Severity:** Medium
- **Area:** [.env.example](../.env.example), [config/settings.py:10-15](../config/settings.py#L10-L15), [pilot/management/commands/seed_demo.py:13](../pilot/management/commands/seed_demo.py#L13) and [:31](../pilot/management/commands/seed_demo.py#L31)
- **Evidence:** By reading. `.env.example` ships `DEBUG=true`. Settings reject only an empty `SECRET_KEY`, so the placeholder text `replace-with-a-long-random-string` is accepted. With `DEBUG` on, secure cookies, HTTPS redirect and HSTS are off and Django shows detailed error pages. `seed_demo` is gated only on `DEBUG` and creates `admin@demo.invalid` with the password printed in the source file. Nothing prevents a database that contains demo accounts from being used with `DEBUG` off.
- **Risk scenario:** A first deployment copies `.env.example` and changes only the host name. The site runs in debug mode with a publicly known signing key. If `seed_demo` is run "to check it works", a full administrator with a published password exists on a public site.
- **Recommendation:** Ship `DEBUG=false` in the example. Reject the placeholder and any key shorter than 50 characters. Refuse to start with `DEBUG` on and a non-local `ALLOWED_HOSTS`. When `DEBUG` is off, refuse logins for `is_demo` users or refuse to start if any exist. Add `manage.py check --deploy` to the release checklist.

### V-11 Third-party scripts without integrity checks; no Content-Security-Policy
- **Severity:** Medium
- **Area:** [static/js/map.js:45-49](../static/js/map.js#L45-L49) and [:74](../static/js/map.js#L74); response headers
- **Evidence:** By reading, and a probe confirmed no `Content-Security-Policy` header is sent. Leaflet, its clustering plug-in and the Google clustering library are loaded from `unpkg.com` at run time with no integrity hash. [ARCHITECTURE.md](ARCHITECTURE.md) already notes the missing policy.
- **Risk scenario:** If the CDN or one of those packages is compromised, the attacker's script runs in every parent's session on the request page. Separately, a parent's browser contacts unpkg and the OpenStreetMap tile servers, which learn the parent's IP address and roughly which neighbourhood they are viewing.
- **Recommendation:** Serve these libraries from the project's own static files. Add a Content-Security-Policy that allows only the site itself plus the chosen map provider. Mention the map provider in the privacy notice.

### V-12 The other party is not notified of forced cancellations
- **Severity:** Medium (low for a dry-run; high if handovers are ever enabled)
- **Area:** [care/services.py:255-264](../care/services.py#L255-L264), callers in [accounts/services.py](../accounts/services.py) and [pilot/services.py:91-101](../pilot/services.py#L91-L101)
- **Evidence:** Verified by probe. Suspending a caregiver cancelled the parent's accepted request and sent no notification to anyone. The same function is used for loss of approval, consent withdrawal and account deletion.
- **Risk scenario:** A parent believes a caregiver is confirmed for tomorrow morning. The caregiver is suspended overnight. The parent finds out only by opening the app.
- **Recommendation:** Notify the other party on every forced cancellation, with a generic text. Add a test.

### V-13 Administrator account protection
- **Severity:** Medium
- **Area:** [config/settings.py:100](../config/settings.py#L100), [ops/views.py:143](../ops/views.py#L143) and [:153](../ops/views.py#L153), [accounts/services.py:122](../accounts/services.py#L122)
- **Evidence:** By reading: administrators sign in through the public form with a password only, and sessions last seven days. Verified by probe: one administrator can suspend another, and opening the user list (e-mail addresses) or a caregiver page (phone number) writes nothing to the audit log. Only document downloads are logged.
- **Risk scenario:** One stolen or guessed administrator password exposes every participant's contact details and all documents. The intruder suspends the other administrators and turns the kill switch off. There is no record of which personal records were viewed.
- **Recommendation:** Add a second factor for administrators. Shorten administrator sessions to hours and re-ask for the password before the kill switch, suspensions and document downloads. Prevent suspending the last active administrator, and alert all administrators when one is suspended. Log views of personal detail pages.

### V-14 Approval needs no note and no second reviewer
- **Severity:** Medium
- **Area:** [accounts/services.py:105-118](../accounts/services.py#L105-L118), [ops/views.py:106-111](../ops/views.py#L106-L111)
- **Evidence:** Verified by probe: a single administrator approved a caregiver with an empty note. By reading: `seed_demo` writes approved profiles directly. Approval is account-wide, so a caregiver approved for one group is discoverable in any group they later join by invitation.
- **What works (covered by existing tests):** only an administrator can change the status, a caregiver cannot approve themselves through any form, transitions follow a fixed table, every change is recorded, and leaving "approved" cancels the caregiver's open requests.
- **Risk scenario:** A caregiver is approved by a hurried click with nothing recorded about what was checked. The operations checklist says to record it, but the system does not require it.
- **Recommendation:** Require a non-empty note to approve. Consider a structured checklist of what was checked, and a second administrator for approval. Decide whether approval should be per group.

### V-15 Audit log can be bulk-edited or deleted
- **Severity:** Low
- **Area:** [pilot/models.py:142-158](../pilot/models.py#L142-L158)
- **Evidence:** Verified by probe. `AuditEvent.objects.filter(...).update(...)`, `.all().delete()` and deleting a single row all succeed. Only re-saving an existing object is blocked, which is all the existing test covers. No application screen exposes these operations.
- **Risk scenario:** Anyone with database or shell access, or a future code path, can rewrite or erase the trail without trace.
- **Recommendation:** Block delete and bulk update in the model manager. In PostgreSQL, grant the application user insert and select only on this table. Copy events to a separate log store.

### V-16 Kill switch fails open in two edge cases; no command-line control
- **Severity:** Low
- **Area:** [ops/views.py:59-62](../ops/views.py#L59-L62), [pilot/models.py:137](../pilot/models.py#L137), [pilot/services.py:30](../pilot/services.py#L30), [pilot/models.py:118](../pilot/models.py#L118)
- **Evidence:** Verified by probe. A POST to the kill-switch URL without the `active` field turns the switch off. Deleting the configuration row recreates it with the switch off. By reading: a missing flag row falls back to defaults in which discovery, requests, map and video are on. The only way to set the switch is the web dashboard.
- **Risk scenario:** During an incident the web login is unavailable (see V-03) and there is no documented alternative. A database restore or cleanup that drops the configuration row silently re-opens the pilot.
- **Recommendation:** Accept only explicit `1` or `0` and reject anything else. Add a `manage.py kill_switch on|off` command and an environment variable that forces the switch on. Document both in the operations checklist. Require a reason to turn it on.

### V-17 Every active group name is shown to any signed-up user
- **Severity:** Low
- **Area:** [pilot/views.py:46](../pilot/views.py#L46), [templates/pilot/join.html](../templates/pilot/join.html)
- **Evidence:** Verified by probe. A newly registered user with no membership saw the names of all active groups in the "request to join" list. Sign-up is open to anyone with an e-mail address.
- **Risk scenario:** Group names are likely to be kindergarten names. Anyone can learn which kindergartens take part and file join requests for administrators to sort through.
- **Recommendation:** Remove the open list and make joining invitation-only, or use neutral group labels.

### V-18 Meeting-link check accepts malformed and non-meeting Zoom URLs
- **Severity:** Low
- **Area:** [integrations/video.py:20-27](../integrations/video.py#L20-L27), [care/views.py:209-210](../care/views.py#L209-L210)
- **Evidence:** Tested directly. Rejected correctly: `http://`, look-alike hosts, `zoom.us@evil.example`, `javascript:`. Accepted: `https://evil.example\@zoom.us/j/1`, `https://user:pw@zoom.us/...`, a non-standard port, and any `zoom.us` path such as an OAuth authorisation URL. Browsers read the backslash form as host `evil.example`. A probe showed Django percent-encodes the backslash in the redirect header, which sends the browser to `zoom.us`, so this is not exploitable through the one place the link is used today. Only an administrator can enter a link.
- **Risk scenario:** A participant gives the administrator "their Zoom link" to paste. If the link is ever rendered as a plain `href`, or the redirect behaviour changes, a crafted link sends both participants to an attacker's page.
- **Recommendation:** Reject backslashes, user-info and ports. Accept only meeting paths (`/j/<digits>`, `/w/<digits>`, `/my/<name>`). Add the cases above as tests.

### V-19 Zoom meetings are never deleted; the join link contains the passcode
- **Severity:** Low (untested against live Zoom)
- **Area:** [integrations/video.py:67-86](../integrations/video.py#L67-L86), [care/services.py:298-312](../care/services.py#L298-L312), `VideoMeeting` in [care/models.py](../care/models.py)
- **Evidence:** By reading. The provider can create a meeting but not delete one. Cancelling or completing a request hides the join page but leaves the Zoom meeting in existence. The join URL returned by Zoom normally embeds the passcode and is stored as plain text. Two quick clicks on "create" would create two Zoom meetings; the second database insert fails on the one-per-request constraint with an unhandled error and leaves an orphan meeting.
- **What works (covered by existing tests against a simulated Zoom):** the host-only start link is discarded, automatic recording is off, a waiting room is on, the topic carries no names, and only the two participants can open the join page after acceptance.
- **Risk scenario:** Someone removed from the pilot still holds a working link to a room on the pilot's Zoom account.
- **Recommendation:** Delete the Zoom meeting when the request closes. Lock the request row and handle the duplicate case. Note for operations: with a waiting room and no join-before-host, someone signed in as the pilot's Zoom host must admit participants, which also means a pilot team member is present in each call. Confirm that this is intended and tell participants.

### V-20 Suspended or locked-out users cannot withdraw consent or delete their account
- **Severity:** Low
- **Area:** [accounts/middleware.py](../accounts/middleware.py), [ops/views.py](../ops/views.py)
- **Evidence:** Verified by probe: a suspended user gets 403 on consent withdrawal and account deletion. By reading: there is no administrator action to erase a user, self-service deletion is offered only to parents and caregivers, and there is no password reset, so a user who forgets their password cannot delete their data.
- **Recommendation:** Add an audited administrator erasure action. Let suspended users reach the consent and deletion pages. Build password reset before the pilot.

### V-21 Deleting an account and re-registering erases verification history
- **Severity:** Low
- **Area:** [accounts/services.py:138-165](../accounts/services.py#L138-L165)
- **Evidence:** Verified by probe. A caregiver set to "suspended" deleted their account, registered again with the same e-mail, and had a clean profile with no review history. They still need a fresh approval.
- **Risk scenario:** The administrator reviewing the new application has no sign that this person was previously suspended or rejected.
- **Recommendation:** Keep a salted hash of the e-mail of accounts deleted while suspended or rejected, and flag a match to the reviewer. Check that this is compatible with the erasure promise made to users.

### V-22 Coordinators see administrator-created multi-use invitation codes
- **Severity:** Low
- **Area:** [templates/pilot/coordinator.html:14](../templates/pilot/coordinator.html#L14), [pilot/views.py:57](../pilot/views.py#L57)
- **Evidence:** Verified by probe. A 50-use caregiver code created by an administrator appeared on the coordinator's page. By reading: anyone who joins with a coordinator-issued code becomes an active member at once, with no administrator approval. The coordinator page correctly shows only display name, role and membership status, limited to the coordinator's own groups (covered by an existing test).
- **Recommendation:** Show coordinators only the codes they created. Decide whether coordinator invitations should create pending memberships.

### V-23 Sign-up reveals registered addresses; addresses can be squatted
- **Severity:** Low
- **Area:** [accounts/views.py:88-90](../accounts/views.py#L88-L90), [accounts/services.py:50-71](../accounts/services.py#L50-L71)
- **Evidence:** By reading. A duplicate address gets a distinct error message. Anyone can register someone else's address; the real owner then cannot sign up, and there is no password reset. Code checking allows five tries per code and three new codes per 15 minutes, roughly 20 guesses per 15 minutes against a million possibilities.
- **Recommendation:** Return the same response for new and existing addresses and send the explanation by e-mail. Delete unverified accounts after a few days. Add a daily cap on code attempts.

### V-24 Deployment hardening gaps in settings
- **Severity:** Low
- **Area:** [config/settings.py:99-112](../config/settings.py#L99-L112), [config/env.py:45-62](../config/env.py#L45-L62)
- **Evidence:** By reading. `X-Forwarded-Proto` is trusted whenever `DEBUG` is off, whether or not a proxy is present. HSTS defaults to one hour. The database configuration has no option to require TLS. `RATELIMIT_ENABLED` can be switched off by environment variable. `manage.py check --deploy` reports five warnings with the current local `.env`; all five come from `DEBUG=true`.
- **Recommendation:** Make proxy trust an explicit setting. Raise HSTS once HTTPS is confirmed. Add `sslmode=require` support. Ignore `RATELIMIT_ENABLED=false` when `DEBUG` is off.

---

## Part B: Concerns and assumptions (not verified)

These could not be confirmed either way from the repository. None of them is a statement that a problem exists.

| ID | Concern | Why it is unverified | What would settle it |
|---|---|---|---|
| C-01 | **Legal and regulatory position.** Whether this pilot, its consent text, storage of identity documents, data about households with children, and caregiver screening meet Israeli law | Outside the scope of a code review. [LIMITATIONS.md](LIMITATIONS.md) already lists these as open gates. Personal details (name, phone, e-mail) are collected at sign-up, before the consent step | Written advice from qualified counsel |
| C-02 | **Child details in free text.** Request "requirements", messages and the caregiver experience text accept any wording. Only on-screen warnings discourage names, addresses or medical details | Depends on what people type. The data model itself has no child or address fields, and an existing test guards that | Review real entries early in the pilot; consider fixed-choice options instead of free text |
| C-03 | **What "approved" means.** The app records that an administrator clicked approve. The procedure behind it is meant to exist outside the app and is not in the repository. The "what we check" page and the admin screen state plainly that it is not a background check | No procedure document to review | A written, signed-off screening procedure |
| C-04 | **Re-identification in a small group.** First name, last initial, neighbourhood and years of experience may identify a caregiver within one kindergarten community. A parent can learn a caregiver's schedule by creating drafts for different time windows | Inherent in the design; depends on group size | Accept in the privacy review or reduce what is shown before acceptance |
| C-05 | **Location precision.** Map markers are the neighbourhood centre snapped to about 1.1 km by 0.9 km, plus an offset derived from the account number. No real position is involved. But `Area` coordinates are stored as entered and nothing stops someone entering a precise point | Areas are edited directly in the database today | Snap or validate coordinates when an area is saved |
| C-06 | **Address search and Google.** When a Google server key is set, the street text a parent types is sent to Google. The app does not store it. A malformed Google response would raise an unhandled error | Not configured; no credentials | Say so in the privacy notice; guard the response parsing; test live |
| C-07 | **Live Zoom and Google behaviour.** Token scope, account plan, key restrictions, and whether participants or the host can record regardless of the "no auto recording" setting | No credentials | Test in a staging account. Restrict the Zoom app to meeting-write scope and the Google keys by referrer and API |
| C-08 | **Concurrency.** Row locks are used throughout, but SQLite ignores them, and no test exercises two actions at once. Two different requests accepted at the same instant by one caregiver could both pass the overlap check | Not reproducible without PostgreSQL | Run the suite on PostgreSQL and add race tests |
| C-09 | **State stored without database rules.** Nothing at database level requires an accepted request to have a caregiver, or forbids parent and caregiver being the same account. The service layer enforces these today | No path was found that breaks it | Add check constraints as a backstop |
| C-10 | **Hosting.** Disk encryption, backups (which will contain documents and the database), log access, where data is hosted, breach procedure | No deployment exists | Review the deployment before go-live |
| C-11 | **Dependencies.** Django 6.1.3 is the only runtime package | No advisory check was run | Add an automated dependency audit |
| C-12 | **UX specification versus code.** `pilot-ux-spec.md` may describe screens or permissions that differ from what is built | Read at heading level only | Compare its permissions section with the "who can see what" table in ARCHITECTURE.md |

---

## Part C: Controls confirmed in place

Confirmed by reading the code and by the existing tests passing. This is a list of what was checked, not a statement that the system is secure.

**Permissions**
- Every administration view carries the administrator check. A logged-in parent, caregiver or coordinator gets 403, including on direct POST.
- The administrator check needs the admin role, the staff flag, an active account and no suspension. The staff flag alone is not enough.
- Sign-up accepts only the parent and caregiver roles, enforced in the service as well as the form.
- A request that is not yours returns 404, the same as one that does not exist. Caregivers cannot see drafts or browse requests. Parents cannot browse caregivers without a draft of their own.
- State-changing URLs reject GET, and CSRF protection is on.
- A suspended account is blocked on every URL except sign-out.

**Data exposure**
- There are no child records and no address fields. A test fails if a model gains one.
- Before acceptance a parent receives exactly eight fields per caregiver: account number, display name, neighbourhood, distance, years of experience, two coarse coordinates and the reasons shown.
- A caregiver sees only requests sent to them.
- Message threads are visible to the two participants only.
- The export contains ids, statuses, counts and timestamps only, is POST-only, administrator-only and audited.

**Requests**
- Transitions follow one table. Illegal moves are refused. Nothing is accepted automatically.
- Expiry is applied both by the job and at the moment of a late response.
- Only the addressed caregiver can respond. A caregiver cannot accept two overlapping requests in sequence.
- Dry-run mode is enforced by a database constraint and a constant with no environment or admin override.

**Secrets and logs**
- All secrets are read from the environment. `.env`, the database file and the document folder are git-ignored. `.env.example` holds placeholders only.
- The Google server key is never sent to the page. Provider error messages contain no secrets or URLs.
- Users appear in logs as `User#<id>`, never by e-mail. Audit metadata holds no names or passwords.

---

## Part D: Kill switch and disabling discovery and requests

**What exists and works (covered by existing tests):**
- An administrator can turn on one emergency switch from the dashboard. It takes effect on the next request with no deploy and no caching.
- While it is on, the server refuses discovery, the map data endpoint, new drafts, sending, accepting, video creation and the video join page. Declining and cancelling stay possible. A banner is shown on every page. Turning it on or off is audited.
- Discovery and requests can also be disabled separately through the `discovery` and `dry_run` flags, each audited.
- Only an administrator can reach these controls.

**What it does not do (verified):**

| Gap | Reference |
|---|---|
| Messaging and "mark completed" continue; accepted requests stay accepted | V-04 |
| It can be unreachable when the login form is throttled | V-03 |
| No command-line or environment control; a POST without the field turns it off; losing the configuration row turns it off | V-16 |
| One administrator can lock the others out and switch it off | V-13 |
| Sign-up, joining groups and document upload are unaffected | V-04 |
| The service functions `set_kill_switch` and `set_flag` do not check who is calling; they rely on the view decorator. This is safe today and fragile if another caller is added | [pilot/services.py:40-57](../pilot/services.py#L40-L57) |

---

## Part E: Missing automated tests

The suite has 104 tests and covers the role matrix, the state machine, discovery eligibility, time zones and the basic privacy boundaries well. These are absent:

1. **Script injection.** A name containing markup must never reach an HTML sink. There are no tests of `map.js` at all.
2. **Profile changes after approval** (V-02).
3. **Throttling.** Behaviour behind a proxy header; per-account lockout; that an administrator can still log in while the public form is being hammered.
4. **Kill switch.** Messaging and completion while on; a malformed POST; a missing configuration row; a non-administrator POST to the configuration, document, group and manual-link URLs (the existing test covers the kill switch, flags, suspension, export and verification status).
5. **Membership and group changes.** Removal and deactivation while requests are open; accepting a request in a group you were removed from.
6. **Messaging rules.** Before acceptance, after the window has passed, and volume limits.
7. **Retention.** Old drafts, stale accepted requests, documents after a decision, unverified accounts, used codes.
8. **Notifications on forced cancellation** (V-12).
9. **Audit immutability** through bulk update and delete.
10. **Meeting-link edge cases** listed in V-18, and the duplicate-meeting race.
11. **Configuration safety.** Placeholder secret; console notifier with `DEBUG` off; demo accounts with `DEBUG` off; `check --deploy` with production-like settings.
12. **Document handling.** Oversized upload, a file that is two formats at once, file removal from disk on each deletion path, the five-document cap under concurrent posts.
13. **Administrator safety.** Suspending the last administrator; audit entries for viewing personal details.
14. **Concurrency on PostgreSQL.** Accept against cancel, accept against expire, double send, invitation use count.
15. **Coordinator scope.** Codes created by others; behaviour when the group is inactive.
16. **Invitation codes.** Guessing limits and expiry boundaries.

There is no continuous-integration configuration, so nothing runs the tests, the linter or a dependency audit automatically.

---

## Suggested order of work

1. **Before any real participant:** V-01, V-02, V-03, V-10, V-09.
2. **Before the first group is onboarded:** V-04, V-05, V-06, V-13, V-14, V-16, V-11.
3. **Before the `document_upload` flag is turned on:** V-08, plus the privacy review already required.
4. **During the pilot:** V-07, V-12, V-15 and the low-severity items.
5. **Before real handovers are even designed:** everything above, C-01 to C-03, and the independent security review of code and hosting that [LIMITATIONS.md](LIMITATIONS.md) already calls for. This document is not that review.
