"""Small cache-backed rate limiter for sensitive endpoints (no third-party dependency).

Counters live in the Django cache. Production must use the shared database cache
(CACHE_BACKEND=database) so that every server process sees the same counters.
"""

from __future__ import annotations

import hashlib
import time
from functools import wraps

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from django.utils.translation import gettext as _


def client_ip(request) -> str:
    """The visitor's address, as far as we can trust it.

    Exactly one of these must match how the site is hosted (production refuses to start otherwise):
    - CLIENT_IP_HEADER: a header that only the hosting platform's own proxy can set (for example
      "Fly-Client-IP"). Safe only when the app cannot be reached except through that proxy.
    - TRUSTED_PROXY_COUNT: how many of our own proxies append to X-Forwarded-For.
    - neither (count 0): the direct connection address.
    """
    header = settings.CLIENT_IP_HEADER
    if header:
        value = request.META.get("HTTP_" + header.upper().replace("-", "_"), "").strip()
        if value:
            return value[:64]
    hops = settings.TRUSTED_PROXY_COUNT
    if hops > 0:
        chain = [part.strip() for part in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if part.strip()]
        if len(chain) >= hops:
            return chain[-hops][:64]
    return request.META.get("REMOTE_ADDR", "unknown")


_client_ip = client_ip


def _key(scope: str, identity: str, window_seconds: int) -> str:
    """One counter per fixed time window. The window number is part of the key, so a counter can
    never have its lifetime shortened or extended by later attempts (whatever the cache backend does)."""
    digest = hashlib.sha256(identity.encode()).hexdigest()[:24]  # fixed-length, no personal data in cache keys
    return f"rl:{scope}:{int(time.time() // window_seconds)}:{digest}"


def count(scope: str, identity: str, window_seconds: int) -> int:
    return cache.get(_key(scope, identity, window_seconds)) or 0


def is_blocked(scope: str, identity: str, limit: int, window_seconds: int) -> bool:
    """True when the counter already reached the limit (does not count a new attempt)."""
    if not settings.RATELIMIT_ENABLED:
        return False
    return count(scope, identity, window_seconds) >= limit


def hit(scope: str, identity: str, limit: int, window_seconds: int) -> bool:
    """Record one attempt. Returns False when the limit is exceeded."""
    if not settings.RATELIMIT_ENABLED:
        return True
    key = _key(scope, identity, window_seconds)
    value = (cache.get(key) or 0) + 1
    cache.set(key, value, timeout=window_seconds + 5)
    return value <= limit


def ratelimit(scope: str, limit: int, window_seconds: int, methods: tuple[str, ...] = ("POST",)):
    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.method in methods:
                identity = f"u{request.user.pk}" if request.user.is_authenticated else f"ip{_client_ip(request)}"
                if not hit(scope, identity, limit, window_seconds):
                    return HttpResponse(_("יותר מדי ניסיונות. נסו שוב בעוד כמה דקות."), status=429, content_type="text/plain; charset=utf-8")
            return view(request, *args, **kwargs)

        return wrapped

    return decorator
