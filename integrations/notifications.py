"""NotificationProvider boundary. The default prints to the server log and sends nothing."""

from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger("pilot.notifications")


class NotificationProvider:
    name = "console"

    def send(self, user, subject: str, body: str) -> None:
        # Development only: shows the text so a developer can read verification codes locally.
        if settings.DEBUG or getattr(settings, "TESTING_NOTIFICATIONS", False):
            logger.info("[DEV notification, nothing sent] to user #%s | %s | %s", user.pk, subject, body)
        else:  # never write message bodies (they can contain codes) to a production log
            logger.warning("Notification to user #%s was NOT sent: no e-mail provider is configured.", user.pk)


class EmailNotificationProvider(NotificationProvider):
    name = "email"

    def send(self, user, subject: str, body: str) -> None:
        try:
            send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=False)
        except Exception:  # noqa: BLE001 - a mail outage must not break the user's action
            logger.warning("Email notification failed for user #%s", user.pk)


def get_notification_provider() -> NotificationProvider:
    if settings.NOTIFICATION_PROVIDER == "email" and getattr(settings, "EMAIL_HOST", ""):
        return EmailNotificationProvider()
    return NotificationProvider()


def notify(user, subject: str, body: str) -> None:
    if user is None or not user.is_active:
        return
    get_notification_provider().send(user, subject, body)
