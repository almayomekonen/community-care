# Known limitations and decisions needing approval

## Gates before any real childcare handover
The handover feature does not exist in this build. Before it is even designed, all of these
need written sign-off from a qualified professional:

1. **Legal** – who may provide this care in Israel and under what conditions; the platform's own
   obligations and liability; whether caregivers could be considered employees; whether and how
   sex-offender / police-certificate checks apply and can lawfully be requested.
2. **Privacy** – obligations under Israeli privacy law for children's data, location data and
   identity documents; hosting location; retention; breach procedure.
3. **Safeguarding** – a screening procedure, code of conduct, reporting and incident procedure,
   designed with a child-protection professional.
4. **Insurance** – liability cover exists for this exact model.
5. **Operations** – a staffed contact line during handover hours; tested incident drill.
6. **Security** – independent security review of this code and its hosting.

## Decisions I made that need your approval
| Decision | Alternative |
|---|---|
| No child records at all (count + age bands only) | Add minimal child profiles later, after privacy review |
| No addresses collected; neighbourhood list instead | Address after acceptance, only once handovers are approved |
| Caregiver must be available for the **whole** requested window | Allow partial matches |
| One request goes to one caregiver at a time | Broadcast to several |
| The parent alone decides whether to proceed; in the trial stage that ends the process | Require both sides |
| Unanswered requests expire after 120 minutes (configurable) | Different default |
| Document upload is off by default | Turn on after privacy review |
| Temporary location sharing is off by default; when on: ~100 m precision, latest position only, one per tap, 60-minute limit, only the person who asked can see it (not administrators) | Turn on after privacy review; different precision or duration |
| **Recommended before turning sharing on:** `LOCATION_SHARE_DECIMALS = 2` (~1 km). In this trial stage nobody meets in person, so "is the caregiver in or near the neighbourhood" is enough; ~100 m can point to a home's block. Keep 3 only if a concrete use needs it (e.g. finding each other at a meeting point once handovers exist). The setting is clamped to 2–3 in code. | Keep 3 (~100 m) |
| Administrators cannot read message threads | Add audited access for handling reports |
| Self-reported experience is shown, labelled as self-reported | Hide until checked |
| Product name "השגחה דחופה" is a neutral working name (`PRODUCT_NAME`) | Your name |
| Demo neighbourhoods are in Tel Aviv–Givatayim with rounded coordinates | Your real pilot area |

## Not built yet
- Blocking between two participants (report-a-concern exists; suspension is the admin's tool).
- Password reset by e-mail; phone verification; SMS/WhatsApp; push notifications.
- Recurring weekly availability (windows are entered one by one).
- Routes, travel time, traffic (distances are approximate straight lines).
- English/Arabic/Russian translations (structure is ready).
- Production deployment, backups, monitoring, Content-Security-Policy.
- Admin editing of the neighbourhood list (currently via seed/database).

## Not verified
- Google Maps and Zoom code paths against the live services (no credentials available). Run `manage.py zoom_check` once you have Zoom credentials.
- Device location on real phones (needs HTTPS; tested in desktop Chrome with simulated positions).
  The temporary location-sharing page has automated tests only; its browser script has not been run in a browser yet.
- Real e-mail delivery.
- Screen-reader testing and testing on physical phones (iOS Safari, Android). Layout was checked in
  Chrome's phone emulation at 320, 375, 390 and 430 px and at 1280 px, not on real devices.
- Dark mode is not designed; the app always uses the light theme.
- Load or concurrency behaviour beyond a small pilot.
