# Pilot operations checklist

For the pilot team. Everything here is a **dry-run**: no child is handed over.

## Before inviting anyone
- [ ] Legal, privacy, safeguarding and insurance review done for a dry-run pilot (see LIMITATIONS.md).
- [ ] Consent wording reviewed; set its version in Admin → Dashboard → Pilot settings.
- [ ] Written caregiver review procedure exists (what "approved for pilot discovery" requires).
- [ ] Neighbourhood list (`Area`) checked for the real pilot area; demo areas removed.
- [ ] Production set up as in README "Going live" (`DEBUG=false`, `CACHE_BACKEND=database` + `createcachetable`, HTTPS); **demo data not loaded**; real e-mail configured and tested.
- [ ] At least two administrators created with `create_staff`; both know where the kill switch is and have read INCIDENT_RESPONSE.md.
- [ ] Someone is named to check the concerns queue daily.
- [ ] A phone number/person participants can reach is communicated outside the app.

## Onboarding a kindergarten group
1. Admin → Groups → create the group.
2. Create invitations (parent / caregiver). Share codes privately, not in open chats.
3. Optionally create a coordinator (`create_staff --role coordinator`) and attach them in the group page.
4. Requests to join without a code appear in the group page; approve only people you can identify.

## Onboarding a parent
1. Parent signs up → verifies e-mail → gives consent → joins with the code → picks a neighbourhood.
2. Confirm with them: no child names, addresses, kindergarten name or medical details anywhere in the app.

## Onboarding a caregiver
1. Caregiver signs up → verifies e-mail → consent → joins group → completes profile → submits for review.
2. Admin → Caregivers → review queue. Carry out the written procedure **outside the app**.
3. Tick only the review steps that were actually carried out (parents see this list), then set the status. Approval needs at least one.
4. Never mark "approved" for a step that did not happen. The status is not a background check.
5. Caregiver adds availability windows.

## Running a dry-run
1. Parent creates a request → picks a caregiver → sends.
2. Caregiver accepts or declines (nothing is accepted automatically; unanswered requests expire).
3. The parent can ask for a 15-minute video introduction. If Zoom is not connected, the dashboard shows "introductions waiting for a link"; open the request and paste a meeting link.
4. The parent decides: proceed or not. In the trial stage the process ends there. Collect feedback outside the app.
5. Review Admin → Requests weekly: time to response, declines, expiries, cancellations.

## If something goes wrong
- Concern about a person → suspend the account (closes their open requests) and/or set verification to "suspended".
- Wider concern → **kill switch** on the dashboard (stops discovery, new requests, acceptances, video).
- Write down what happened; the audit log (Admin → Log) shows who did what and when.
- Real emergency → emergency services. This app is not an emergency service.

## Ending or leaving the pilot
- A participant can withdraw consent or delete their account themselves.
- `purge_old_data` removes closed requests older than the retention period.
