from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from care.models import AvailabilityWindow, CareRequest
from pilot.models import PilotConfiguration
from pilot.services import audit


class Command(BaseCommand):
    help = "Delete closed requests (with their messages) and past availability older than the retention period."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only report what would be deleted.")

    def handle(self, *args, **options):
        days = PilotConfiguration.load().retention_days
        cutoff = timezone.now() - timedelta(days=days)
        requests = CareRequest.objects.filter(closed_at__lt=cutoff)
        windows = AvailabilityWindow.objects.filter(end__lt=cutoff)
        counts = {"requests": requests.count(), "availability_windows": windows.count()}
        if not options["dry_run"]:
            requests.delete()
            windows.delete()
            audit(None, "retention.purged", retention_days=days, **counts)
        self.stdout.write(f"{'Would delete' if options['dry_run'] else 'Deleted'}: {counts} (older than {days} days)")
