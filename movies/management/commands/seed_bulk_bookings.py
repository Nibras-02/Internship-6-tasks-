"""Generate a large amount of TEST data for the dashboard.

    python manage.py seed_bulk_bookings                 (100,000 bookings)
    python manage.py seed_bulk_bookings --delete        (removes them again)

Everything made here is recognisable: booking payment references start with "BULK-"
and users are named bulk_user_N and cannot log in. Shows are in the past, so they
never appear for booking.
"""
import random
import secrets
from datetime import datetime, time, timedelta

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from movies.models import BULK_PREFIX, Booking, Movie, Screen, Show
from movies.seats import VALID_SEATS

USER_PREFIX = "bulk_user_"
BATCH = 2000
# Bookings per hour of the day (0-23): quiet nights, busy evenings.
HOUR_WEIGHTS = [1, 1, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 7, 6, 6, 7, 9, 12, 14, 13, 10, 6, 3]


class Command(BaseCommand):
    help = "Create 100,000+ test bookings spread over the past year."

    def add_arguments(self, parser):
        parser.add_argument("--count", type=int, default=100_000)
        parser.add_argument("--users", type=int, default=2000)
        parser.add_argument("--delete", action="store_true", help="Remove the generated data")
        parser.add_argument("--if-missing", action="store_true", help="Do nothing if test data already exists")

    def handle(self, *args, **options):
        if options["delete"]:
            return self.delete()
        existing = Booking.objects.filter(payment_reference__startswith=BULK_PREFIX).exists()
        if existing:
            if options["if_missing"]:
                return
            raise CommandError("Test bookings already exist. Run with --delete first.")
        movies = list(Movie.objects.filter(is_active=True))
        screens = list(Screen.objects.all())
        if not movies or not screens:
            raise CommandError("Add movies and theaters first.")
        if options["count"] < 1 or options["users"] < 1:
            raise CommandError("--count and --users must be positive.")
        with transaction.atomic():  # all or nothing
            self.create(options["count"], options["users"], movies, screens)
        self.stdout.write(self.style.SUCCESS(f"Created {options['count']} test bookings."))

    def create(self, count, user_count, movies, screens):
        random.seed(42)
        now = timezone.now()
        today = timezone.localdate()
        password = make_password(None)  # unusable: nobody can log in as these
        users = User.objects.bulk_create(
            [
                User(
                    username=f"{USER_PREFIX}{n}",
                    password=password,
                    date_joined=now - timedelta(days=random.randint(0, 364), seconds=random.randint(0, 86399)),
                )
                for n in range(user_count)
            ],
            batch_size=BATCH,
        )

        # First decide how full every show is, until enough bookings are planned.
        plans = []  # (screen, movie, start time, price, [(seats, cancelled)])
        planned = 0
        while planned < count:
            day = today - timedelta(days=random.randint(1, 365))
            start = timezone.make_aware(datetime.combine(day, time(random.choice([10, 13, 16, 19, 22]))))
            target, sold, items = random.randint(8, len(VALID_SEATS)), 0, []
            while sold < target and planned < count:
                seats = min(random.choices([1, 2, 3, 4], [30, 45, 15, 10])[0], len(VALID_SEATS) - sold)
                cancelled = random.random() < 0.06
                items.append((seats, cancelled))
                sold += 0 if cancelled else seats  # a cancelled seat can be sold again
                planned += 1
            plans.append((random.choice(screens), random.choice(movies), start, random.choice([150, 180, 220, 300]), items))

        shows = Show.objects.bulk_create(
            [Show(screen=s, movie=m, start_time=t, price=p) for s, m, t, p, _ in plans], batch_size=BATCH
        )

        # created_at normally means "now"; switch that off to spread bookings over the year.
        created_field = Booking._meta.get_field("created_at")
        created_field.auto_now_add = False
        try:
            batch, number = [], 0
            for show, (_, _, start, price, items) in zip(shows, plans):
                for seats, cancelled in items:
                    number += 1
                    hour = random.choices(range(24), HOUR_WEIGHTS)[0]
                    day = timezone.localdate(start) - timedelta(days=random.randint(1, 6))
                    created = timezone.make_aware(
                        datetime.combine(day, time(hour, random.randint(0, 59), random.randint(0, 59)))
                    )
                    amount = price * seats
                    batch.append(
                        Booking(
                            user=random.choice(users),
                            show=show,
                            seat_count=seats,
                            amount=amount,
                            status=Booking.Status.CANCELLED if cancelled else Booking.Status.CONFIRMED,
                            cancelled_at=created + timedelta(hours=random.randint(1, 20)) if cancelled else None,
                            refund_amount=amount if cancelled else 0,
                            created_at=created,
                            reference=f"BL{number:010d}",
                            verification_token=secrets.token_urlsafe(24),
                            payment_reference=f"{BULK_PREFIX}{number}",
                        )
                    )
                    if len(batch) >= BATCH:
                        Booking.objects.bulk_create(batch)
                        batch = []
            Booking.objects.bulk_create(batch)
        finally:
            created_field.auto_now_add = True

    @transaction.atomic
    def delete(self):
        bulk = Booking.objects.filter(payment_reference__startswith=BULK_PREFIX)
        show_ids = list(bulk.values_list("show_id", flat=True).distinct())
        removed = bulk.count()
        bulk.delete()
        for start in range(0, len(show_ids), BATCH):
            Show.objects.filter(pk__in=show_ids[start:start + BATCH], bookings__isnull=True).delete()
        # Only the generated accounts: they have an unusable password ("!..."), so a real person who
        # happens to be called bulk_user_something is never deleted.
        User.objects.filter(username__startswith=USER_PREFIX, password__startswith="!").delete()
        self.stdout.write(self.style.SUCCESS(f"Removed {removed} test bookings."))
