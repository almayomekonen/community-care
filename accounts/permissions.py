"""Server-side role checks. Templates hide links too, but these are the real gate."""

from __future__ import annotations

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied


def role_required(*roles: str):
    def decorator(view):
        @login_required
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.user.role not in roles or request.user.is_suspended:
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapped

    return decorator


def pilot_admin_required(view):
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_pilot_admin:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapped
