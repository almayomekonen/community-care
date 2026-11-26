# Product vision and temporary pilot assumptions

## Vision (what the product is)
A parent learns at short notice that childcare is unavailable, and still has to work. They ask
for childcare for a specific time and approximate area, and see nearby caregivers who (1) belong
to a community approved for the pilot, (2) completed the pilot's caregiver review, and (3) marked
themselves available for that time. Before deciding, the parent can hold a short video
introduction with a caregiver.

The "trial stage / no real handover" restriction is a **temporary safety gate**, not the product's
identity. It is still enforced in code and in the database (see LIMITATIONS.md).

## Assumptions I made (change these when you decide otherwise)
| # | Assumption | Where it lives |
|---|---|---|
| 1 | Working product name is the neutral "השגחה דחופה". No logo or branding. | `PRODUCT_NAME` in `.env` / `config/settings.py` |
| 2 | One designated pilot administrator approves community membership and reviews caregivers. No community governance, no second reviewer. | `ops/` screens; `accounts/services.py` |
| 3 | A "community" is a pilot group. People join by invitation code or by an administrator approving their request. | `pilot/models.py` |
| 4 | The review consists of four possible steps: identity document shown, interview, reference call, personally known to the coordinator. The administrator ticks only the steps actually done; at least one is required to approve. | `PILOT_REVIEW_STEPS` in `config/settings.py` |
| 5 | Parents are always told what is **not** checked: criminal record/background, qualifications, self-reported experience, insurance. | `PILOT_NOT_CHECKED` in `config/settings.py` |
| 6 | The introduction call is 15 minutes, never recorded, and only possible after the caregiver answered "available". | `INTRO_CALL_MINUTES`; `care/services.py` |
| 7 | The decision to go ahead belongs to the parent alone. In the trial stage, deciding to proceed ends the process; nothing further is arranged. | `care.services.complete_dry_run` |
| 8 | On phones, matches open as a list (it always works); the map is one tap away. | `static/js/map.js` |
| 9 | "Relevant needs" stays a short free-text field with a warning not to enter names, addresses or medical details. | `care/forms.py` |

## What "approved" means in this build
`Submitted` = the caregiver filled in a profile and sent it. Nothing has been checked.
`Reviewed` = a pilot administrator recorded which review steps were actually carried out.
`Approved for pilot discovery` = the administrator approved, with at least one recorded step.
Each caregiver's profile shows exactly which steps were done, which were not, and when.
It is never a background check, legal clearance, or a statement that someone is safe.

## Where docs/pilot-ux-spec.md is superseded
That specification was written when the product was framed as a drill. These points now differ:
- Wording: "drill / תרגול" as the product's identity is replaced by "request for childcare" plus a
  permanent "trial stage – no real handover" notice.
- Completion: the spec recommended both sides confirm (D-10); the parent now decides alone.
- Reviewer checklist (gap G-08) is implemented as the recorded review steps.
- Still open from the spec: feedback after a request (G-01), report-a-problem (G-02), needs as
  fixed tags instead of free text (G-03/D-06).

## Security review status (docs/pilot-security-review.md)
| Finding | Severity | Status |
|---|---|---|
| V-01 name rendered as HTML on the map | High | **Fixed.** Tooltip removed; names accept letters, spaces, hyphen, apostrophe only; test forbids HTML sinks in the map script. |
| V-02 approved caregiver edits profile | High | **Fixed.** Name, area or experience change revokes approval until re-review. |
| V-03 shared login throttle | High | **Fixed.** Only failed attempts count, per account + visitor address; proxy header trusted only when configured; shared cache required in production. |
| V-04 kill switch gaps | Medium | **Fixed** for messages and decisions; command-line control added (V-16). Sign-up and joining still work during a stop. |
| V-05 community removal | Medium | **Fixed.** Leaving/removal/deactivation closes open requests; answering requires membership of that community. Consent-version change blocks new actions but does not close accepted requests. |
| V-06 messaging / parallel requests / report | Medium | **Fixed**: messages only after "available"; one live request per time window; report-a-concern added. No block feature. |
| V-09 codes in logs | Medium | **Fixed.** Production refuses to start without real e-mail; bodies are not logged outside development. |
| V-10 unsafe defaults | Medium | **Fixed.** Example ships DEBUG=false; weak keys and DEBUG on public hosts refuse to start; demo accounts cannot sign in outside development. |
| V-12 silent forced cancellations | Medium | **Fixed.** The other party is notified. |
| V-14 approval needs no note | Medium | **Partly**: at least one recorded review step is required. No second reviewer. |
| V-07, V-08, V-11, V-13 | Medium | **Open**: retention gaps, document storage, no Content-Security-Policy / script integrity, no admin two-factor. |
| V-15, V-17–V-24 | Low | **Open** (V-16 fixed). |

An independent re-check found V-02 and V-03 only partly fixed and raised two High issues (H-1, H-2).
They were fixed and the reviewer's second pass found no High finding remaining in the code, subject to
five checks on the deployed site. Details: docs/pilot-security-recheck.md.

## Additional assumptions in this increment
| # | Assumption |
|---|---|
| 10 | Device location is optional, requested only on tap, rounded to about 1 km before sending, and stored only in that rounded form. Caregivers never share device location; they choose a neighbourhood. |
| 11 | A shared location must be within 5 km of a pilot neighbourhood, otherwise the parent picks one by hand. |
| 12 | Zoom introductions: participants can start without the pilot's Zoom host (`ZOOM_HOST_MUST_START=false`). |
| 13 | A parent can have one live (sent or accepted) request per time window. Messages open only after the caregiver answered "available". |
| 14 | Administrators may read a request's messages only when it has been reported; each viewing is logged; the consent text (version pilot-v2) says so. |
| 15 | Suggested response times and steps for concerns are in docs/INCIDENT_RESPONSE.md and need professional review. |
