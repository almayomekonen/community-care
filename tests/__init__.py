"""Automated tests. Run with: uv run python manage.py test"""

import logging

# Keep test output readable: simulated notifications and expected 403/404 responses are not printed.
logging.getLogger("pilot.notifications").propagate = False
logging.getLogger("django.request").setLevel(logging.CRITICAL)
logging.getLogger("django.security.csrf").setLevel(logging.CRITICAL)
