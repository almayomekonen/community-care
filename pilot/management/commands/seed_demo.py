"""Synthetic demo data. Every record is flagged is_demo and every person is fictional."""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import CaregiverProfile, ParentProfile, User, VerificationReview, VerificationStatus
from care.models import AvailabilityWindow
from pilot.models import Area, ConsentRecord, Invitation, Membership, PilotConfiguration, PilotGroup

DEMO_PASSWORD = "demo-pilot-1234"
# Approximate neighbourhood centres, rounded. Illustrative only - review before real use.
AREAS = [
    ("הצפון הישן", "תל אביב-יפו", 32.09, 34.78), ("לב העיר", "תל אביב-יפו", 32.07, 34.77),
    ("פלורנטין", "תל אביב-יפו", 32.06, 34.77), ("רמת אביב", "תל אביב-יפו", 32.11, 34.80),
    ("יד אליהו", "תל אביב-יפו", 32.06, 34.79), ("מרכז גבעתיים", "גבעתיים", 32.07, 34.81),
]
CAREGIVERS = [
    ("דנה", "לוי", "הצפון הישן", 4, 6, VerificationStatus.APPROVED), ("יוסי", "כהן", "לב העיר", 3, 12, VerificationStatus.APPROVED),
    ("מיכל", "אברהם", "פלורנטין", 5, 3, VerificationStatus.APPROVED), ("רות", "שפירא", "רמת אביב", 3, 30, VerificationStatus.APPROVED),
    ("נועה", "פרץ", "מרכז גבעתיים", 5, 2, VerificationStatus.SUBMITTED), ("אבי", "מזרחי", "יד אליהו", 3, 1, VerificationStatus.NOT_STARTED),
]


class Command(BaseCommand):
    help = "Load clearly-marked synthetic demo data for local development. Refuses to run unless DEBUG is on."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("Demo data can only be loaded when DEBUG=true.")
        now = timezone.now()
        version = PilotConfiguration.load().consent_version
        areas = {name: Area.objects.get_or_create(name=name, city=city, defaults={"lat": lat, "lng": lng, "is_demo": True})[0] for name, city, lat, lng in AREAS}
        group = PilotGroup.objects.filter(is_demo=True).first()
        if group is None:
            group = PilotGroup.objects.create(name="[דמו] קהילת הדוגמה", description="קהילת הדגמה - נתונים בדויים", is_demo=True)
        # Demo approvals created before review steps were recorded get a fictional record, so the profile screen has content.
        for review in VerificationReview.objects.filter(caregiver__user__is_demo=True, to_status=VerificationStatus.APPROVED, checks=[]):
            review.checks = ["interview", "references"]
            review.save(update_fields=["checks"])

        def person(email, first, last, role, **extra):
            user = User.objects.filter(email=email).first()
            if user is None:
                user = User.objects.create_user(email=email, password=DEMO_PASSWORD, first_name=first, last_name=last, role=role,
                                                email_verified_at=now, is_demo=True, **extra)
            return user

        def enrol(user):
            Membership.objects.get_or_create(user=user, group=group, defaults={"status": Membership.Status.ACTIVE})
            if not ConsentRecord.objects.filter(user=user, version=version, withdrawn_at__isnull=True).exists():
                ConsentRecord.objects.create(user=user, version=version)

        admin = person("admin@demo.invalid", "מנהלת", "דמו", User.Role.ADMIN, is_staff=True)
        coordinator = person("coordinator@demo.invalid", "רכזת", "דמו", User.Role.COORDINATOR)
        Membership.objects.get_or_create(user=coordinator, group=group, defaults={"status": Membership.Status.ACTIVE, "is_coordinator": True})

        parent = person("parent@demo.invalid", "תמר", "דמו", User.Role.PARENT)
        ParentProfile.objects.get_or_create(user=parent, defaults={"area": areas["לב העיר"]})
        enrol(parent)
        new_parent = person("newparent@demo.invalid", "עומר", "דמו", User.Role.PARENT)
        ParentProfile.objects.get_or_create(user=new_parent)

        tomorrow = (timezone.localtime(now) + timedelta(days=1)).replace(hour=7, minute=0, second=0, microsecond=0)
        for index, (first, last, area, radius, years, status) in enumerate(CAREGIVERS, start=1):
            user = person(f"caregiver{index}@demo.invalid", first, last, User.Role.CAREGIVER)
            profile, created = CaregiverProfile.objects.get_or_create(user=user, defaults={
                "area": areas[area], "service_radius_km": radius, "experience_years": years,
                "experience_summary": "[נתוני דמו] ניסיון בדוי לצורך הדגמה בלבד.", "verification_status": status,
            })
            enrol(user)
            if created and status == VerificationStatus.APPROVED:
                VerificationReview.objects.create(caregiver=profile, from_status=VerificationStatus.NOT_STARTED, to_status=VerificationStatus.SUBMITTED, actor=user)
                VerificationReview.objects.create(caregiver=profile, from_status=VerificationStatus.SUBMITTED, to_status=status, actor=admin,
                                                  note="[demo seed - fictional]", checks=["interview", "references"] if index % 2 else ["interview", "community_known"])
            if created:
                for day in range(5):
                    AvailabilityWindow.objects.create(caregiver=user, start=tomorrow + timedelta(days=day), end=tomorrow + timedelta(days=day, hours=12))

        if not Invitation.objects.filter(group=group, revoked_at__isnull=True, expires_at__gt=now).exists():
            for role in (Invitation.Role.PARENT, Invitation.Role.CAREGIVER):
                Invitation.objects.create(group=group, role=role, max_uses=20, expires_at=now + timedelta(days=30), created_by=admin)

        self.stdout.write(self.style.SUCCESS("Demo data loaded (all fictional, flagged is_demo)."))
        self.stdout.write(f"Password for every demo account: {DEMO_PASSWORD}")
        self.stdout.write("Accounts: admin@demo.invalid, coordinator@demo.invalid, parent@demo.invalid, newparent@demo.invalid, caregiver1..6@demo.invalid")
        for invitation in Invitation.objects.filter(group=group, revoked_at__isnull=True):
            self.stdout.write(f"Invitation code ({invitation.role}): {invitation.code}")
