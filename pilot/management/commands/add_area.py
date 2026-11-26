from django.core.management.base import BaseCommand, CommandError

from pilot.models import Area


class Command(BaseCommand):
    help = "Add (or update) a real pilot neighbourhood with an approximate centre. Example: add_area 'רמת אביב' 'תל אביב-יפו' 32.11 34.80"

    def add_arguments(self, parser):
        parser.add_argument("name")
        parser.add_argument("city")
        parser.add_argument("lat", type=float)
        parser.add_argument("lng", type=float)

    def handle(self, *args, **options):
        if not (29.0 <= options["lat"] <= 33.6 and 34.0 <= options["lng"] <= 36.0):
            raise CommandError("These coordinates are not in Israel. Use latitude then longitude, e.g. 32.11 34.80.")
        area, created = Area.objects.update_or_create(
            name=options["name"], city=options["city"], defaults={"lat": round(options["lat"], 2), "lng": round(options["lng"], 2), "is_active": True, "is_demo": False}
        )
        self.stdout.write(self.style.SUCCESS(f"{'Added' if created else 'Updated'} area #{area.pk} (centre rounded to about 1 km)."))
