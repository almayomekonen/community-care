"""Settings for the backup-care pilot. All secrets come from environment variables."""

import os
import ssl
from pathlib import Path

import certifi

from .env import database_config, env_bool, env_int, env_list, env_str, load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# Some Python installations (notably on macOS) ship without a list of trusted certificate
# authorities, which makes every outbound HTTPS/SMTP connection fail. Use the certifi bundle then.
if ssl.get_default_verify_paths().cafile is None and not os.environ.get("SSL_CERT_FILE"):
    os.environ["SSL_CERT_FILE"] = certifi.where()

DEBUG = env_bool("DEBUG", False)
SECRET_KEY = env_str("SECRET_KEY")
if not DEBUG and (len(SECRET_KEY) < 50 or "replace-with" in SECRET_KEY):
    raise RuntimeError("SECRET_KEY must be a random string of at least 50 characters when DEBUG is off (see .env.example).")
if not SECRET_KEY:
    SECRET_KEY = "dev-only-insecure-key-not-for-any-real-data"

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "localhost,127.0.0.1" if DEBUG else "")


def _is_local_host(host: str) -> bool:
    """Development machines and home/office networks only (so a phone on the same Wi-Fi can be used for testing)."""
    import ipaddress

    if host in {"localhost", "testserver"} or host.endswith(".local") or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


if DEBUG and not all(_is_local_host(h) for h in ALLOWED_HOSTS):
    raise RuntimeError("DEBUG=true is only allowed with local ALLOWED_HOSTS. A public site must run with DEBUG=false.")
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accounts",
    "pilot",
    "care",
    "integrations",
    "ops",
]

MIDDLEWARE = [
    "config.health.HealthCheckMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",  # serves the app's own static files in production
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "accounts.middleware.SuspendedUserMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "pilot.context_processors.pilot_state",
            ],
        },
    },
]

DATABASES = {"default": database_config(env_str("DATABASE_URL"), BASE_DIR)}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "accounts:login"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Hebrew-first. Source strings are Hebrew and wrapped in gettext, so more languages
# can be added later with translation catalogs under locale/.
LANGUAGE_CODE = "he"
LANGUAGES = [("he", "עברית")]
LOCALE_PATHS = [BASE_DIR / "locale"]
USE_I18N = True
TIME_ZONE = "Asia/Jerusalem"
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
if not DEBUG:
    STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
    }
    WHITENOISE_MANIFEST_STRICT = False

# Verification documents live OUTSIDE any web-served folder and are only streamed
# through an authenticated, audited admin view.
PRIVATE_STORAGE_ROOT = Path(env_str("PRIVATE_STORAGE_ROOT") or BASE_DIR / "private_storage")
MAX_DOCUMENT_BYTES = 5 * 1024 * 1024

# --- Security ---------------------------------------------------------------
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 60 * 60 * 24 * 7
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", True)
    SECURE_HSTS_SECONDS = env_int("SECURE_HSTS_SECONDS", 3600)
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

RATELIMIT_ENABLED = env_bool("RATELIMIT_ENABLED", True)
# How many of OUR reverse proxies are in front of the app (0 = none; the header is then ignored).
TRUSTED_PROXY_COUNT = env_int("TRUSTED_PROXY_COUNT", 0)
# Or: a header that only the hosting platform's proxy can set, e.g. "Fly-Client-IP" on Fly.io.
CLIENT_IP_HEADER = env_str("CLIENT_IP_HEADER")
if not DEBUG and not CLIENT_IP_HEADER and os.environ.get("TRUSTED_PROXY_COUNT", "").strip() == "":
    # Guessing here is dangerous both ways: too low and every visitor shares one address (one person's
    # failed sign-ins block everyone); too high and anyone can fake their address.
    raise RuntimeError("When DEBUG is off, state how visitors' addresses are found: set CLIENT_IP_HEADER or TRUSTED_PROXY_COUNT (0 if there is no proxy).")
# "database" shares rate-limit counters between server processes (run `manage.py createcachetable` once).
CACHE_BACKEND = env_str("CACHE_BACKEND", "memory").lower()
if CACHE_BACKEND == "database":
    # Large limit so throttle counters are not evicted while an attack is filling the table.
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "pilot_cache", "OPTIONS": {"MAX_ENTRIES": 200000}}}
else:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    if not DEBUG:
        raise RuntimeError("Set CACHE_BACKEND=database when DEBUG is off, so sign-in throttling works across server processes.")

# --- Pilot identity & review process (temporary pilot assumptions; see docs/PILOT_ASSUMPTIONS.md) ---
# Neutral working name. No branding has been chosen.
PRODUCT_NAME = env_str("PRODUCT_NAME", "השגחה דחופה")
# The steps of the pilot's caregiver review. A pilot administrator ticks only the steps that were
# actually carried out; parents see exactly that record. Nothing here is a background check, and
# no step may be added that claims one unless a lawful process really exists and is recorded.
PILOT_REVIEW_STEPS = {
    "identity_document": "מסמך מזהה הוצג לצוות הפיילוט",
    "interview": "שיחת היכרות עם צוות הפיילוט",
    "references": "שיחה עם ממליץ/ה אחד/ת לפחות",
    "community_known": "מוכר/ת אישית לרכז/ת הקהילה",
}
# What the pilot does NOT check. Always shown to parents next to the review record.
PILOT_NOT_CHECKED = [
    "רישום פלילי או בדיקת רקע",
    "הכשרה או תעודות מקצועיות",
    "הניסיון המדווח (דיווח עצמי בלבד)",
    "ביטוח",
]
INTRO_CALL_MINUTES = 15
# Temporary location sharing between the two participants of an accepted request (off by default,
# feature flag "location_sharing"). A share ends after this many minutes, or when the request's
# time window ends, whichever is first. Shared positions are rounded to LOCATION_SHARE_DECIMALS
# decimal places (3 = about 100 m) before storage; search/matching keeps its separate ~1 km grid.
LOCATION_SHARE_MINUTES = 60
LOCATION_SHARE_DECIMALS = 3

# --- Pilot safety gate -------------------------------------------------------
# Real childcare handovers are NOT part of this build. This constant is deliberately
# not configurable from the environment or the admin area. Changing it requires a code
# change, which must only happen after the gates in docs/LIMITATIONS.md are approved.
REAL_HANDOVER_ENABLED = False

# --- Integrations (all optional; the app works without any of them) ----------
# Maps: "none" (list only), "google", or "osm" (OpenStreetMap tiles, no key).
MAPS_PROVIDER = env_str("MAPS_PROVIDER", "none").lower()
GOOGLE_MAPS_BROWSER_KEY = env_str("GOOGLE_MAPS_BROWSER_KEY")  # public, referrer-restricted
GOOGLE_MAPS_SERVER_KEY = env_str("GOOGLE_MAPS_SERVER_KEY")  # secret, server only
GOOGLE_MAPS_MAP_ID = env_str("GOOGLE_MAPS_MAP_ID")

# Video: "disabled", "manual" (admin pastes a link), or "zoom" (Server-to-Server OAuth).
VIDEO_PROVIDER = env_str("VIDEO_PROVIDER", "manual").lower()
ZOOM_ACCOUNT_ID = env_str("ZOOM_ACCOUNT_ID")
ZOOM_CLIENT_ID = env_str("ZOOM_CLIENT_ID")
ZOOM_CLIENT_SECRET = env_str("ZOOM_CLIENT_SECRET")
ZOOM_HOST_USER = env_str("ZOOM_HOST_USER")
ZOOM_HOST_MUST_START = env_bool("ZOOM_HOST_MUST_START", False)
VIDEO_ALLOWED_LINK_HOSTS = env_list("VIDEO_ALLOWED_LINK_HOSTS", "zoom.us")

# Notifications: "console" never sends anything outside this machine.
NOTIFICATION_PROVIDER = env_str("NOTIFICATION_PROVIDER", "console").lower()
if not DEBUG and not (NOTIFICATION_PROVIDER == "email" and env_str("EMAIL_HOST")):
    # Otherwise verification codes would be written to the server log and nobody could sign up.
    raise RuntimeError("When DEBUG is off, set NOTIFICATION_PROVIDER=email and EMAIL_HOST (real e-mail delivery is required).")
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
if NOTIFICATION_PROVIDER == "email":
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = env_str("EMAIL_HOST")
    EMAIL_PORT = env_int("EMAIL_PORT", 587)
    EMAIL_HOST_USER = env_str("EMAIL_HOST_USER")
    EMAIL_HOST_PASSWORD = env_str("EMAIL_HOST_PASSWORD")
    EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)
    EMAIL_TIMEOUT = 10  # a mail outage must not hang a page
DEFAULT_FROM_EMAIL = env_str("DEFAULT_FROM_EMAIL", "pilot@localhost")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
