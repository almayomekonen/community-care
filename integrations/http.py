"""Minimal JSON-over-HTTPS helper (standard library only) so providers are easy to mock."""

from __future__ import annotations

import json
import socket
import ssl
import urllib.error
import urllib.request


class ProviderError(Exception):
    """An external provider failed or is misconfigured. Never contains secrets.

    ``status``: the HTTP status, when there was one. ``uncertain``: True when the provider may have
    carried out a write anyway (timeout or broken answer after the request was sent, or a 5xx), so a
    caller must not simply repeat a create call.
    """

    def __init__(self, message: str, *, status: int | None = None, uncertain: bool = False):
        super().__init__(message)
        self.status, self.uncertain = status, uncertain


def _never_reached_server(reason) -> bool:
    """Errors that happen before the request could arrive (name lookup, refused connection, bad certificate)."""
    return isinstance(reason, (socket.gaierror, ConnectionRefusedError, ssl.SSLCertVerificationError)) or "CERTIFICATE_VERIFY_FAILED" in str(reason)


def request_json(method: str, url: str, *, headers: dict | None = None, body: dict | None = None, timeout: int = 10) -> dict:
    if not url.startswith("https://"):
        raise ProviderError("Only HTTPS provider URLs are allowed.")
    writes = method.upper() not in {"GET", "HEAD"}
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})  # noqa: S310
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:  # noqa: S310
            return json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        # The status lets callers explain 401/403/404/429 without exposing the response body.
        raise ProviderError(f"Provider returned HTTP {exc.code}", status=exc.code, uncertain=writes and exc.code >= 500) from None
    except urllib.error.URLError as exc:
        if "CERTIFICATE_VERIFY_FAILED" in str(exc.reason):
            raise ProviderError("The provider's security certificate could not be verified on this machine") from None
        raise ProviderError("Provider is unreachable (network problem or timeout)", uncertain=writes and not _never_reached_server(exc.reason)) from None
    except (TimeoutError, ValueError):
        raise ProviderError("Provider is unreachable or returned an invalid response", uncertain=writes) from None
