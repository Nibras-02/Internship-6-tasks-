"""Entry point for the background worker on Vercel (see pyproject.toml)."""
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from config.celery import app  # noqa: E402
from movies import tasks  # noqa: E402,F401  (registers the email task)

__all__ = ["app"]
