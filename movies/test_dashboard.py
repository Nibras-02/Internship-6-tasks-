"""Task 6 tests: dashboard numbers, date range, CSV export, permissions, bulk data."""
import csv
import io
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import Permission, User
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from . import analytics
from .models import Booking, City, Language, Movie, Screen, Show, Theater
from .services import popularity_subquery


class DashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.today = timezone.localdate()
        cls.movie = Movie.objects.create(
            title="=Formula", language=Language.objects.create(name="English"), release_date=cls.today
        )
        theater = Theater.objects.create(name="Harbour", city=City.objects.create(name="Kochi"))
        screen = Screen.objects.create(theater=theater, name="Screen 1")
        # Today at noon, so the show is inside "today" at any hour the tests run.
        cls.show = Show.objects.create(
            movie=cls.movie, screen=screen, start_time=analytics.midnight(cls.today) + timedelta(hours=12), price=100
        )
        cls.buyer = User.objects.create_user("buyer")
        cls.admin = User.objects.create_superuser("boss", password="x-test-only")
        cls.first = Booking.objects.create(user=cls.buyer, show=cls.show, seat_count=2)
        cls.second = Booking.objects.create(user=cls.buyer, show=cls.show, seat_count=3)
        cls.cancelled = Booking.objects.create(user=cls.buyer, show=cls.show, seat_count=1)
        cls.cancelled.status = Booking.Status.CANCELLED
        cls.cancelled.save()
        cls.old = Booking.objects.create(user=cls.buyer, show=cls.show, seat_count=4)
        Booking.objects.filter(pk=cls.old.pk).update(created_at=timezone.now() - timedelta(days=400))

    def test_amount_and_refund_are_recorded(self):
        self.assertEqual(self.first.amount, Decimal(200))
        self.assertEqual(self.cancelled.refund_amount, Decimal(100))
        self.assertIsNotNone(self.cancelled.cancelled_at)
        self.show.price = 999
        self.show.save()
        self.assertEqual(Booking.objects.get(pk=self.first.pk).amount, Decimal(200))  # history is kept

    def test_summary_and_date_range(self):
        data = analytics.summary(self.today, self.today)
        self.assertEqual((data["revenue"], data["bookings"], data["tickets"]), (500, 2, 5))
        self.assertEqual((data["cancellations"], data["refunds"]), (1, 100))
        self.assertEqual(data["new_users"], 2)
        wide = analytics.summary(self.today - timedelta(days=500), self.today)
        self.assertEqual(wide["revenue"], 900)
        self.assertEqual(analytics.summary(self.today - timedelta(days=9), self.today - timedelta(days=1))["revenue"], 0)
        self.assertEqual(analytics.current_revenue(), {"today": 500, "week": 500, "month": 500, "year": 500})

    def test_trends_for_every_period(self):
        for period, _ in analytics.PERIODS:
            rows = analytics.trend(self.today, self.today, period)
            self.assertEqual((len(rows), rows[0]["revenue"]), (1, 500))
            self.assertEqual(analytics.cancellation_trend(self.today, self.today, period)[0]["refunds"], 100)
            self.assertEqual(analytics.user_growth(self.today, self.today, period)[-1]["total_users"], 2)
        self.assertEqual(analytics.trend(self.today, self.today, "month")[0]["period"], self.today.replace(day=1))

    def test_rankings_occupancy_and_peak_hours(self):
        self.assertEqual(analytics.top_movies(self.today, self.today)[0]["revenue"], 500)
        self.assertEqual(analytics.top_theaters(self.today, self.today)[0]["tickets"], 5)
        row = analytics.occupancy(self.today, self.today)[0]
        # 2 + 3 + 4 confirmed seats of this show, out of 40 (the show is counted once).
        self.assertEqual((row["shows"], row["sold"], row["seats"], row["percent"]), (1, 9, 40, 22.5))
        hours = analytics.peak_hours(self.today, self.today)
        self.assertEqual(len(hours), 24)
        self.assertEqual(hours[timezone.localtime(self.first.created_at).hour]["bookings"], 2)

    def test_only_permitted_users(self):
        for name in ("dashboard", "export_csv"):
            url = reverse(name)
            self.client.logout()
            self.assertEqual(self.client.get(url).status_code, 302)
            self.client.force_login(self.buyer)
            self.assertEqual(self.client.get(url).status_code, 403)
            self.client.force_login(self.admin)
            self.assertEqual(self.client.get(url).status_code, 200)
        analyst = User.objects.create_user("analyst")
        analyst.user_permissions.add(Permission.objects.get(codename="view_dashboard"))
        self.client.force_login(analyst)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_page_refresh_and_bad_dates(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("dashboard"))
        for text in ["Revenue now", "Peak booking hours", "Most booked movies", "Top theaters", "occupancy",
                     "Cancellations and refunds", "User growth", "22.5%"]:
            self.assertContains(page, text)
        self.assertIn("no-store", page["Cache-Control"])
        partial = self.client.get(reverse("dashboard"), headers={"x-requested-with": "fetch"})
        self.assertNotContains(partial, "<html")
        bad = self.client.get(reverse("dashboard"), {"start": "2030-01-01", "end": "2020-01-01"})
        self.assertContains(bad, "must be before")
        self.assertEqual(self.client.get(reverse("dashboard"), {"start": "nonsense"}).status_code, 200)
        self.assertEqual(self.client.get(reverse("export_csv"), {"report": "nope"}).status_code, 400)

    def test_csv_exports(self):
        self.client.force_login(self.admin)
        for report in ["bookings", "revenue", "movies", "theaters", "occupancy", "hours", "cancellations", "users"]:
            response = self.client.get(reverse("export_csv"), {"report": report})
            self.assertIn("attachment", response["Content-Disposition"])
            rows = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode())))
            self.assertGreater(len(rows), 1, report)
            if report == "bookings":
                self.assertEqual(len(rows), 4)  # header + 3 bookings of the last 30 days
            if report == "movies":
                self.assertEqual(rows[1][0], "'=Formula")  # cannot run as a spreadsheet formula

    def test_query_count_does_not_grow_with_data(self):
        self.client.force_login(self.admin)

        def queries():
            with CaptureQueriesContext(connection) as captured:
                self.client.get(reverse("dashboard"))
            return len(captured)

        before = queries()
        for n in range(15):
            Booking.objects.create(user=User.objects.create_user(f"u{n}"), show=self.show, seat_count=1)
        self.assertEqual(queries(), before)
        self.assertGreater(before, 5)

    def test_bulk_data_can_be_made_and_removed(self):
        before = (Booking.objects.count(), Show.objects.count(), User.objects.count())
        call_command("seed_bulk_bookings", count=500, users=20, stdout=io.StringIO())
        bulk = Booking.objects.filter(payment_reference__startswith="BULK-")
        self.assertEqual(bulk.count(), 500)
        self.assertGreater(bulk.dates("created_at", "month").count(), 6)
        self.assertFalse(Show.objects.filter(bookings__in=bulk, start_time__gt=timezone.now()).exists())
        with self.assertRaises(CommandError):
            call_command("seed_bulk_bookings", count=5)
        call_command("seed_bulk_bookings", count=5, if_missing=True)
        popularity = Movie.objects.annotate(p=popularity_subquery()).get(pk=self.movie.pk).p
        self.assertEqual(popularity, 9)  # generated bookings do not count
        call_command("seed_bulk_bookings", delete=True, stdout=io.StringIO())
        self.assertEqual((Booking.objects.count(), Show.objects.count(), User.objects.count()), before)
