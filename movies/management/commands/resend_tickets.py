"""Queue ticket emails that are still pending or have failed:  python manage.py resend_tickets"""
from django.core.management.base import BaseCommand

from movies.booking import queue_ticket_email
from movies.models import Booking


class Command(BaseCommand):
    help = "Queue pending and failed ticket emails again."

    def handle(self, *args, **options):
        waiting = [Booking.EmailStatus.PENDING, Booking.EmailStatus.FAILED]
        ids = list(
            Booking.objects.filter(status=Booking.Status.CONFIRMED, email_status__in=waiting)
            .values_list("pk", flat=True)
        )
        queued = sum(queue_ticket_email(pk) for pk in ids)
        self.stdout.write(f"Queued {queued} of {len(ids)} ticket email(s).")
