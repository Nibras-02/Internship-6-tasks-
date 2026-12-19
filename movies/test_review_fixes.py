"""Tests for the problems found in the code review (admin permissions, movie ranking)."""
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import analytics
from .models import Booking, Language, Movie, Show
from .test_seats import make_show


class AdminActionPermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.show = make_show()
        cls.buyer = User.objects.create_user("buyer")

    def setUp(self):
        self.booking = Booking.objects.create(user=self.buyer, show=self.show, seat_count=1)
        self.url = reverse("admin:movies_booking_changelist")

    def staff(self, *codenames):
        user = User.objects.create_user("staff" + "".join(codenames)[:20], is_staff=True)
        user.user_permissions.add(*Permission.objects.filter(codename__in=codenames))
        return user

    def run_action(self, user, action):
        self.client.force_login(user)
        return self.client.post(self.url, {"action": action, "_selected_action": [self.booking.pk]})

    def test_view_only_staff_cannot_cancel_a_booking(self):
        viewer = self.staff("view_booking")
        page = self.client.force_login(viewer) or self.client.get(self.url)
        self.assertNotContains(page, "cancel_and_refund")  # the action is not even offered
        self.run_action(viewer, "cancel_and_refund")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CONFIRMED)
        self.assertEqual(self.booking.refund_amount, 0)

    def test_staff_who_may_change_bookings_can_cancel(self):
        self.run_action(self.staff("view_booking", "change_booking"), "cancel_and_refund")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CANCELLED)

    def test_view_only_staff_cannot_resend_tickets(self):
        self.run_action(self.staff("view_booking"), "resend_ticket")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.email_status, Booking.EmailStatus.NOT_REQUIRED)  # nothing was queued


class MostBookedRankingTests(TestCase):
    def test_movies_are_ranked_by_bookings_not_by_revenue(self):
        show_a = make_show()  # price 150
        movie_b = Movie.objects.create(
            title="Expensive", language=Language.objects.get(name="English"), release_date=timezone.localdate()
        )
        show_b = Show.objects.create(movie=movie_b, screen=show_a.screen, start_time=show_a.start_time, price=5000)
        user = User.objects.create_user("fan")
        for _ in range(3):
            Booking.objects.create(user=user, show=show_a, seat_count=1)  # 3 bookings, 450 in total
        Booking.objects.create(user=user, show=show_b, seat_count=1)  # 1 booking, 5000 in total
        today = timezone.localdate()
        rows = analytics.top_movies(today, today)
        self.assertEqual([row["show__movie__title"] for row in rows], ["Seats", "Expensive"])
        self.assertEqual([row["bookings"] for row in rows], [3, 1])
        self.assertGreater(rows[1]["revenue"], rows[0]["revenue"])  # revenue is still reported
