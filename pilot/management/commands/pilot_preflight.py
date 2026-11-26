"""One command that says whether this deployment is fit for real pilot participants."""

from django.conf import settings
from django.core.cache import cache
from django.core.management.base import BaseCommand
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from accounts.models import User
from care.models import CareRequest
from integrations.maps import maps_status
from integrations.video import video_status
from pilot.models import Area, FeatureFlag, PilotConfiguration, PilotGroup
from pilot.services import flag_enabled


class Command(BaseCommand):
    help = "Check configuration and data before inviting real participants. Exits with an error if a blocking check fails."

    def handle(self, *args, **options):
        results = []

        def check(ok, label, blocking=True):
            results.append((bool(ok), blocking, label))

        check(not settings.DEBUG, "DEBUG is off")
        check(settings.REAL_HANDOVER_ENABLED is False and [c[0] for c in CareRequest.Mode.choices] == ["dry_run"], "Real child handover is disabled in code")
        secure = settings.SESSION_COOKIE_SECURE and settings.CSRF_COOKIE_SECURE and getattr(settings, "SECURE_SSL_REDIRECT", False)
        check(secure, "Secure cookies and HTTPS redirect are on")
        check(settings.CACHE_BACKEND == "database", "Shared (database) cache is configured")
        try:
            cache.set("preflight", "1", 10)
            check(cache.get("preflight") == "1", "Cache table works (createcachetable was run)")
        except Exception:  # noqa: BLE001
            check(False, "Cache table works (run: python manage.py createcachetable)")
        check(settings.NOTIFICATION_PROVIDER == "email" and getattr(settings, "EMAIL_HOST", ""), "Real e-mail (SMTP) is configured")
        check(not MigrationExecutor(connection).migration_plan(MigrationExecutor(connection).loader.graph.leaf_nodes()), "Database migrations are up to date")
        demo = User.objects.filter(is_demo=True).count() + PilotGroup.objects.filter(is_demo=True).count() + Area.objects.filter(is_demo=True).count()
        check(demo == 0, f"No demo accounts or demo data ({demo} demo records found)")
        admins = User.objects.filter(role=User.Role.ADMIN, is_staff=True, is_active=True, is_suspended=False, is_demo=False).count()
        check(admins >= 1, f"At least one real administrator exists ({admins})")
        check(admins >= 2, "A second administrator exists (recommended)", blocking=False)
        check(Area.objects.filter(is_active=True, is_demo=False).exists(), "At least one real neighbourhood exists (add_area)")
        check(PilotGroup.objects.filter(is_active=True, is_demo=False).exists(), "At least one real community exists", blocking=False)
        check(not PilotConfiguration.load().kill_switch_active, "Emergency stop is off", blocking=False)
        sharing = flag_enabled(FeatureFlag.Key.LOCATION_SHARING)
        check(not sharing, "Live location sharing is " + ("ON: confirm the privacy review approved it" if sharing else "off (default)"), blocking=False)
        video, maps = video_status(), maps_status()
        check(not video["problem"], f"Video provider: {video['active']}" + (f" ({video['problem']})" if video["problem"] else ""), blocking=False)
        check(not maps["problem"], f"Maps provider: {maps['active']}", blocking=False)
        how = f"header {settings.CLIENT_IP_HEADER}" if settings.CLIENT_IP_HEADER else f"TRUSTED_PROXY_COUNT={settings.TRUSTED_PROXY_COUNT}"
        check(True, f"Visitor address is taken from: {how}. CONFIRM on the admin dashboard from two networks (the address shown must differ)", blocking=False)

        failed = False
        for ok, blocking, label in results:
            mark = "OK  " if ok else ("FAIL" if blocking else "WARN")
            failed = failed or (blocking and not ok)
            self.stdout.write(f"[{mark}] {label}")
        self.stdout.write("")
        if failed:
            self.stdout.write(self.style.ERROR("NOT READY: fix the FAIL lines before inviting anyone."))
            raise SystemExit(1)
        self.stdout.write(self.style.SUCCESS("Configuration checks passed. This does not replace the legal, safeguarding and security sign-offs."))
