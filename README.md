# Urgent childcare pilot (working name: "השגחה דחופה")

A Hebrew-first, mobile-first web app for a **closed pilot**: a parent whose childcare falls through
at short notice finds nearby, available caregivers from their own approved community, sees what the
pilot actually reviewed about each one, and can hold a short video introduction before deciding.

> **Trial stage.** As a temporary safety gate, this build cannot arrange a real child handover. It makes no legal,
> safeguarding, background-check or insurance claims. See [docs/LIMITATIONS.md](docs/LIMITATIONS.md).

## What you need

- [uv](https://docs.astral.sh/uv/) (installs the right Python and the dependencies for you)

## Run it on your computer

```bash
uv sync                               # install dependencies
cp .env.example .env                  # then set SECRET_KEY to any long random text; keep DEBUG=true
uv run python manage.py migrate       # create the database (a local SQLite file)
uv run python manage.py seed_demo     # load fictional demo people (only works when DEBUG=true)
uv run python manage.py runserver     # open http://127.0.0.1:8000
```

`seed_demo` prints the demo accounts, their shared password and two invitation codes.
Useful demo sign-ins: `parent@demo.invalid`, `caregiver1@demo.invalid`, `admin@demo.invalid`,
`coordinator@demo.invalid`, and `newparent@demo.invalid` (to walk through onboarding).

In development no e-mail is sent: verification codes are printed in the terminal running the server.
To see the map without any key, set `MAPS_PROVIDER=osm` in `.env`.

## Check that everything works

```bash
uv run python manage.py test          # 204 automated tests
uv run ruff check .                   # code style / common mistakes
uv run python manage.py check         # framework self-check
```

## Test location matching (on your computer)
1. `uv run python manage.py runserver`, open http://localhost:8000 (location needs `localhost` or HTTPS).
2. Sign in as `parent@demo.invalid` → "אני צריך/ה השגחה" → "שימוש במיקום שלי (משוער)" → allow.
3. If you are not physically in the demo area you will see "outside the pilot area": choose a neighbourhood
   by hand instead (that is the denied/out-of-area path). To simulate being there: Chrome → DevTools →
   ⋮ → More tools → Sensors → Location → Other → latitude `32.09`, longitude `34.78`.
4. Pick "מחר בבוקר", an age band, and search. Results are ordered by approximate distance.

## Test a real Zoom introduction
1. Follow "Zoom introductions" in docs/INTEGRATIONS.md, then run `uv run python manage.py zoom_check --create-test-meeting`.
2. Restart the server. As the parent send a request; as the caregiver answer "אני זמין/ה";
   as the parent tap "בקשת שיחת היכרות".
3. Both accounts now show "הצטרפות לשיחה". Open it on two devices, accept the notice, and talk.

## Going live with real people (minimum)
Set in the server's `.env`: `DEBUG=false`, a 50+ character `SECRET_KEY`, your real `ALLOWED_HOSTS`,
`CACHE_BACKEND=database`, `NOTIFICATION_PROVIDER=email` with the `EMAIL_*` values, HTTPS in front, and
`TRUSTED_PROXY_COUNT` if a proxy is used. Then run `migrate`, `createcachetable`, `create_staff`.
The app refuses to start if these are unsafe. Do **not** run `seed_demo`.
Step-by-step hosting instructions: docs/STAGING_DEPLOYMENT.md. Before inviting anyone: docs/PILOT_LAUNCH_CHECKLIST.md.

## Everyday commands

| Command | What it does |
|---|---|
| `uv run python manage.py create_staff you@example.org` | Create a real pilot administrator (asks for a password) |
| `uv run python manage.py create_staff x@example.org --role coordinator` | Create a kindergarten/community coordinator |
| `uv run python manage.py pilot_preflight` | Is this deployment fit for real participants? |
| `uv run python manage.py add_area 'name' 'city' 32.07 34.77` | Add a real neighbourhood |
| `uv run python manage.py zoom_check` | Check the Zoom connection step by step (see docs/INTEGRATIONS.md) |
| `uv run python manage.py kill_switch on` / `off` / `status` | Emergency stop from the server, without signing in |
| `uv run python manage.py expire_requests` | Expire unanswered requests (schedule every few minutes) |
| `uv run python manage.py purge_old_data --dry-run` | Show what the retention clean-up would delete |

## Where things are

| Folder | Contents |
|---|---|
| `accounts/` | Users, roles, sign-up, e-mail verification, caregiver verification workflow |
| `pilot/` | Pilot groups, invitations, consent, feature flags, kill switch, audit log |
| `care/` | Availability, discovery, care requests (state machine), messages, video meetings |
| `integrations/` | Adapters: maps, video (Zoom), notifications |
| `ops/` | Pilot administrator area |
| `templates/`, `static/` | Hebrew RTL pages, styles, map script |
| `tests/` | Automated tests |
| `docs/` | Vision and pilot assumptions, architecture, operations checklist, integrations, limitations |
