import getpass

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import User
from pilot.services import audit


class Command(BaseCommand):
    help = "Create a pilot administrator or a community coordinator. The password is typed interactively, never passed as an argument."

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("--role", choices=["admin", "coordinator"], default="admin")
        parser.add_argument("--first-name", default="")
        parser.add_argument("--last-name", default="")

    def handle(self, *args, **options):
        email = options["email"].lower()
        if User.objects.filter(email=email).exists():
            raise CommandError("A user with this e-mail already exists.")
        password = getpass.getpass("Password (min 10 chars): ")
        if len(password) < 10 or password != getpass.getpass("Repeat password: "):
            raise CommandError("Passwords do not match or are too short.")
        is_admin = options["role"] == "admin"
        user = User.objects.create_user(
            email=email, password=password, role=options["role"], is_staff=is_admin,
            first_name=options["first_name"], last_name=options["last_name"], email_verified_at=timezone.now(),
        )
        audit(None, "staff.created", user, role=options["role"])
        self.stdout.write(self.style.SUCCESS(f"Created {options['role']} account #{user.pk}."))
