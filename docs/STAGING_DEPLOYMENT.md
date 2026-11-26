# Staging deployment (Fly.io)

**Status: prepared and rehearsed locally; NOT yet deployed.** Deploying creates paid resources on
your Fly.io account and needs e-mail credentials that only you have, so the commands below are
for you to run. Everything up to that point was verified on this computer (see "What was verified").

## Why Fly.io
The `fly` tool was installed and signed in on the first development computer. On a new computer install it
first (Windows: `winget install Fly-io.flyctl`, or see fly.io/docs/flyctl/install) and run `fly auth login`. It deploys straight from this
folder (no Git needed), gives an `https://<name>.fly.dev` address with a certificate automatically,
keeps secrets in its own store, and offers a small persistent disk. One small machine in the EU
(Frankfurt) is enough for a limited pilot. Expect a small monthly charge (one shared machine plus a
1 GB disk); check Fly's current pricing before you start.

Design choice for staging: the database is a single SQLite file on the persistent disk. That is
the simplest thing that works for a handful of testers on ONE machine. Move to PostgreSQL before
a wider pilot (set `DATABASE_URL=postgres://...`; the app already supports it, plus `uv add "psycopg[binary]"`).

## What you need before starting
| Item | Why | Where it goes |
|---|---|---|
| SMTP account (host, port, user, password, a "from" address you are allowed to send from) | Sign-up codes and notifications. The app refuses to start without it. | Fly secrets |
| A unique app name | Becomes the web address | `fly.toml` |
| (Later) Zoom Server-to-Server OAuth credentials | Automatic introduction meetings | Fly secrets |

Type secrets only into your own terminal or the Fly dashboard. Never into chat, never into a file in this folder.

## Steps
Run these in a terminal in this folder. Replace `my-pilot` with your app name everywhere.

1. **Name the app.** In `fly.toml`, change `app = "CHANGE-ME-pilot-staging"` to `app = "my-pilot"`.
2. **Create the app and its disk.**
   ```
   fly apps create my-pilot
   fly volumes create pilot_data --region fra --size 1 --app my-pilot
   ```
3. **Set the secrets** (one command; a leading space keeps it out of most shells' history):
   ```
    fly secrets set --app my-pilot \
      SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(64))')" \
      ALLOWED_HOSTS="my-pilot.fly.dev" \
      CSRF_TRUSTED_ORIGINS="https://my-pilot.fly.dev" \
      EMAIL_HOST="smtp.your-provider.example" EMAIL_PORT="587" EMAIL_USE_TLS="true" \
      EMAIL_HOST_USER="..." EMAIL_HOST_PASSWORD="..." \
      DEFAULT_FROM_EMAIL="pilot@your-domain.example"
   ```
   Non-secret settings (`DEBUG=false`, shared cache, how visitor addresses are found, database location) are already in `fly.toml`.

   **On Windows (PowerShell)** the command above does not work (`python3`, `\` line breaks), and PowerShell
   keeps every typed command in its history file even with a leading space. Instead:
   ```
   $k = uv run python -c "import secrets; print(secrets.token_urlsafe(64))"
   fly secrets set --app my-pilot SECRET_KEY="$k" ALLOWED_HOSTS="my-pilot.fly.dev" CSRF_TRUSTED_ORIGINS="https://my-pilot.fly.dev"; Remove-Variable k
   fly secrets import --app my-pilot
   ```
   `fly secrets import` waits for lines to be pasted: paste `EMAIL_HOST=...`, `EMAIL_PORT=587`, `EMAIL_USE_TLS=true`,
   `EMAIL_HOST_USER=...`, `EMAIL_HOST_PASSWORD=...`, `DEFAULT_FROM_EMAIL=...` (one per line), then press Ctrl+Z and Enter.
   What you paste there is not saved in the command history. (Or set the e-mail values in the Fly dashboard → Secrets.)
4. **Deploy.** `fly deploy` — builds the image, starts one machine, runs database migrations and
   creates the cache table at start-up. Wait for "1 desired, 1 placed, 1 healthy".
5. **Create two administrators** (you are asked for a password each time; it is not shown or stored anywhere else):
   ```
   fly ssh console --pty --app my-pilot -C "pilot-manage create_staff you@example.org --first-name Your --last-name Name"
   fly ssh console --pty --app my-pilot -C "pilot-manage create_staff second-admin@example.org"
   ```
6. **Add your real neighbourhoods** (approximate centre; it is rounded to about 1 km):
   ```
   fly ssh console --app my-pilot -C "pilot-manage add_area 'שם השכונה' 'שם העיר' 32.07 34.77"
   ```
7. **Run the pre-flight check.** It must end with "Configuration checks passed":
   ```
   fly ssh console --app my-pilot -C "pilot-manage pilot_preflight"
   ```
8. **Confirm the visitor-address setting.** Sign in as an administrator and look at "הכתובת שלך לפי השרת" on the
   dashboard, once on Wi-Fi and once on mobile data. The two addresses must be different, and neither may start with
   `172.`, `10.` or `fd`. If they are the same, sign-in protection is not working: stop and fix `CLIENT_IP_HEADER` in `fly.toml`.
9. **Send yourself a real e-mail** by signing up at `https://my-pilot.fly.dev` with your own address.
   If no code arrives within a minute, check `fly logs --app my-pilot` and your SMTP provider's dashboard.
10. Work through [PILOT_LAUNCH_CHECKLIST.md](PILOT_LAUNCH_CHECKLIST.md).

Do **not** run `seed_demo` on staging (it refuses anyway when `DEBUG=false`).

## Zoom on staging
Create the Zoom app as described in [INTEGRATIONS.md](INTEGRATIONS.md), then:
```
 fly secrets set --app my-pilot ZOOM_ACCOUNT_ID="..." ZOOM_CLIENT_ID="..." ZOOM_CLIENT_SECRET="..." ZOOM_HOST_USER="host@your-domain.example"
fly ssh console --app my-pilot -C "pilot-manage zoom_check --create-test-meeting --keep"
```
Only when that prints a join link: change `VIDEO_PROVIDER = "zoom"` in `fly.toml` and run `fly deploy`.
Until then the app uses manually pasted links.

## Day-to-day
| Need | Command |
|---|---|
| Logs | `fly logs --app my-pilot` |
| Emergency stop without signing in | `fly ssh console --app my-pilot -C "pilot-manage kill_switch on --reason '...'"` |
| Deploy a new version | `fly deploy` |
| Disk snapshots (backups) | `fly volumes snapshots list <volume-id>` (Fly takes them daily) |
| Take the site offline | `fly scale count 0 --app my-pilot` |

## What was verified, and how
| Check | Result |
|---|---|
| Container image builds; starts as an unprivileged user on a root-owned disk; migrations and cache table created at start-up | Verified locally with Docker |
| Health probe on an internal address; HTTP redirected to HTTPS; unknown host names rejected | Verified locally with Docker |
| Full flow with `DEBUG=false`, HTTPS (temporary local certificate), database cache, real SMTP delivery to a local mail server, no demo data: sign-up by e-mail code, consent, community invitation, caregiver review, location denied/granted, matching, profile, introduction with a manual link, concern report, suspension, emergency stop | Verified locally, 38 of 38 scripted checks pass on the current code (first run: 35; two failures were mistakes in the script, one led to a small fix) |
| Unsafe settings refuse to start (weak key, DEBUG on a public host, no shared cache, no e-mail) | Verified locally |
| Re-checked on the second (Windows) computer, 2026-11-26: image builds, starts as the unprivileged user (uid 999) owning the disk, migrations + cache table at start-up, `/healthz` ok, HTTP→HTTPS 301, unknown host 400, `kill_switch status` and `pilot_preflight` run through `pilot-manage`, `seed_demo` refused | Verified locally with Docker. Two fixes were needed first: the committed Dockerfile's build step failed the newer visitor-address start-up check (now covered by a test), and Windows line endings broke the shell scripts (now prevented by `.gitattributes`) |
| The same on Fly.io itself (volume mount, `fly ssh` commands, the `Fly-Client-IP` header, health check) | **Not verified** – nothing has been deployed |
| Real e-mail delivery through your SMTP provider | **Not verified** – no credentials |
| Zoom meeting creation and a two-person call | **Not verified** – no credentials. Only confirmed that Zoom's server is reachable and rejects invalid credentials cleanly |

## Known gaps on this staging design
- One machine, one SQLite file: no redundancy; a deploy means a few seconds of downtime.
- No scheduled jobs: unanswered requests expire when anyone next opens a page; `purge_old_data` must be run by hand.
- Map tiles and map scripts load from public servers (OpenStreetMap, unpkg); no Content-Security-Policy yet.
- No two-factor sign-in for administrators.
