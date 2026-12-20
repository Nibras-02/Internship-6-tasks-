"""Check payments that are still "waiting" against Razorpay:  python manage.py reconcile_payments

Paid ones are booked, failed ones close and free their seats, abandoned ones expire. The profile page
does this for one user when it opens; this command does it for everybody (run it now and then, or from a scheduler).
"""
from django.core.management.base import BaseCommand

from movies.razorpay_gateway import refresh_all_waiting_payments


class Command(BaseCommand):
    help = "Settle or expire payments that are still waiting."

    def handle(self, *args, **options):
        checked = refresh_all_waiting_payments()
        self.stdout.write(f"Checked {checked} waiting payment(s).")
