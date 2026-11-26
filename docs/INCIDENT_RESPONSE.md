# Responding to concerns and incidents (pilot administrators)

These are working defaults for a small pilot. They are **not** legal advice; have a safeguarding
professional and a lawyer review them before real participants join. Response times are my
suggested defaults, not commitments the software enforces.

## How a concern reaches you
- A participant taps "דיווח על בעיה" (on a request or in their account). The other party is not told.
- Every administrator gets a notification (e-mail, when e-mail is configured).
- The dashboard shows "דיווחים פתוחים"; the queue is Admin → דיווחים על בעיות.

The report form tells people to call 100 / 101 first if anyone is in immediate danger. Reports
are not read in real time.

## What to do, in order
| Step | Action | Where |
|---|---|---|
| 1 | Read the report the same day (suggested: within 4 working hours for "safety"/"identity"). Mark it "בטיפול". | Report page |
| 2 | If a person may be at risk or someone is not who they claim: **suspend the account now**. This closes their open requests and tells the other side the request was cancelled. | "השעיית החשבון" on the report page |
| 3 | If the concern is wider than one person: turn on the **emergency stop**. It blocks searching, new requests, answers, messages, decisions and video. | Dashboard, or on the server: `uv run python manage.py kill_switch on --reason "..."` |
| 4 | If needed, read the messages of the reported request. Each viewing is written to the audit log. | "עיון בהודעות הבקשה" |
| 5 | For a caregiver: set the review status to "מושעה" or "נדחה" if the review no longer stands. | Caregiver page |
| 6 | Contact the reporter by e-mail; contact the other party only if it is safe to do so. | Outside the app |
| 7 | Suspected harm to a child, or a suspected offence: contact the police and follow the legal reporting duty. **Ask your lawyer now what that duty is for you**, before the pilot starts. | Outside the app |
| 8 | Write what was done in the internal note and close the report. | Report page |

## Things the software does for you
- Suspension, loss of approval, leaving a community and consent withdrawal all cancel open requests and notify the other party.
- An approved caregiver who edits their name, area or experience loses approval until you review again.
- The audit log (Admin → יומן ביקורת) records suspensions, status changes, reports, thread viewings, exports and the emergency stop.

## Things it does not do
- No phone or SMS alerts; no on-call rota. Decide who checks the queue, and how often.
- No blocking between two participants (suspension is the only tool).
- No automatic deletion of Zoom meetings after a call.
- No second administrator approval for any action.
