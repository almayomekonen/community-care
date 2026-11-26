from django.db import connection
from django.http import HttpResponse


class HealthCheckMiddleware:
    """Answers the hosting platform's health probe before anything else runs.

    Platforms probe the app by its internal address, which is (correctly) not in ALLOWED_HOSTS,
    so this must come before host validation and the HTTPS redirect. It reveals nothing but "ok".
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path == "/healthz":
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT 1")
            except Exception:  # noqa: BLE001
                return HttpResponse("database unavailable", status=503, content_type="text/plain")
            return HttpResponse("ok", content_type="text/plain")
        return self.get_response(request)
