"""Celery runs slow jobs (like email) in a separate worker process."""
import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("config")
app.config_from_object("django.conf:settings", namespace="CELERY")  # reads CELERY_* settings
app.autodiscover_tasks()  # finds tasks.py in each app

# Every 5 minutes (when the worker runs with -B, or Celery beat): re-queue ticket emails that were lost.
app.conf.beat_schedule = {
    "recover-pending-ticket-emails": {"task": "movies.tasks.recover_pending_emails_task", "schedule": 300.0},
}
