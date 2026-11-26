from django.core.management.base import BaseCommand

from care.services import expire_due


class Command(BaseCommand):
    help = "Mark sent requests whose response deadline has passed as expired. Safe to run every few minutes."

    def handle(self, *args, **options):
        self.stdout.write(f"Expired {expire_due()} request(s).")
