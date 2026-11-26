from django.shortcuts import render
from django.urls import reverse


class SuspendedUserMiddleware:
    """A suspended account can sign out and nothing else. Enforced on the server for every URL."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and user.is_suspended:
            if request.path != reverse("accounts:logout"):
                return render(request, "accounts/suspended.html", status=403)
        return self.get_response(request)
