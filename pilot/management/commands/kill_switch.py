from django.core.management.base import BaseCommand

from pilot.models import PilotConfiguration
from pilot.services import set_kill_switch


class Command(BaseCommand):
    help = "Turn the emergency stop on or off from the server itself, without signing in to the website."

    def add_arguments(self, parser):
        parser.add_argument("state", choices=["on", "off", "status"])
        parser.add_argument("--reason", default="set from the command line")

    def handle(self, *args, **options):
        if options["state"] != "status":
            set_kill_switch(None, options["state"] == "on", options["reason"])
        config = PilotConfiguration.load()
        self.stdout.write(f"Emergency stop is {'ON' if config.kill_switch_active else 'off'}" + (f" ({config.kill_switch_reason})" if config.kill_switch_active else ""))
