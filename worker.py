"""Entry point for the background worker on Vercel (see pyproject.toml)."""
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
# Vercel runs tasks inside an async loop; allow database access in this worker only.
os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
django.setup()

from config.celery import app  # noqa: E402
from movies import tasks  # noqa: E402,F401  (registers the email task)

__all__ = ["app"]
