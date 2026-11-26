from django.urls import include, path
from django.views.generic import RedirectView

from accounts import views as account_views

urlpatterns = [
    path("", account_views.home, name="home"),
    path("about/checks/", account_views.what_we_check, name="what_we_check"),
    path("manifest.webmanifest", account_views.manifest, name="manifest"),
    path("sw.js", account_views.service_worker, name="service_worker"),
    # A plain path (no start-up lookup in the static files manifest, which does not exist yet on a fresh server).
    path("favicon.ico", RedirectView.as_view(url="/static/icons/icon.svg")),
    path("offline/", account_views.offline, name="offline"),
    path("account/", include("accounts.urls")),
    path("pilot/", include("pilot.urls")),
    path("care/", include("care.urls")),
    path("ops/", include("ops.urls")),
]
