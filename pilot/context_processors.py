from django.conf import settings

from .models import PilotConfiguration
from .services import all_flags


def _nav_badge(user) -> int:
    """Small number shown on the bottom navigation: things waiting for this user."""
    if not user.is_authenticated or user.is_suspended:
        return 0
    if user.is_caregiver:
        from django.utils import timezone

        from care.models import CareRequest

        return CareRequest.objects.filter(caregiver=user, status=CareRequest.Status.SENT, expires_at__gt=timezone.now()).count()
    if user.is_pilot_admin:
        from accounts.models import CaregiverProfile, VerificationStatus

        return CaregiverProfile.objects.filter(verification_status__in=[VerificationStatus.SUBMITTED, VerificationStatus.NEEDS_REVIEW]).count()
    return 0


def pilot_state(request):
    config = PilotConfiguration.load()
    user = getattr(request, "user", None)
    return {
        "product_name": settings.PRODUCT_NAME, "pilot_config": config, "pilot_flags": all_flags(), "debug_mode": settings.DEBUG,
        "nav_badge": _nav_badge(user) if user is not None else 0,
    }
