"""Minimal JSON-over-HTTPS helper (standard library only) so providers are easy to mock."""

from __future__ import annotations

import json
import urllib.error
import urllib.request


class ProviderError(Exception):
    """An external provider failed or is misconfigured. Never contains secrets."""


def request_json(method: str, url: str, *, headers: dict | None = None, body: dict | None = None, timeout: int = 10) -> dict:
    if not url.startswith("https://"):
        raise ProviderError("Only HTTPS provider URLs are allowed.")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})  # noqa: S310
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:  # noqa: S310
            return json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        error = ProviderError(f"Provider returned HTTP {exc.code}")
        error.status = exc.code  # lets callers explain 401/403/404/429 without exposing the response body
        raise error from None
    except urllib.error.URLError as exc:
        if "CERTIFICATE_VERIFY_FAILED" in str(exc.reason):
            raise ProviderError("The provider's security certificate could not be verified on this machine") from None
        raise ProviderError("Provider is unreachable (network problem or timeout)") from None
    except (TimeoutError, ValueError):
        raise ProviderError("Provider is unreachable or returned an invalid response") from None
