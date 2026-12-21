"""Tests for the second round of review findings: strict 2-minute hold, real refunds, overlapping
shows, email recovery, QR entry, dashboard data, recommendations and PostgreSQL concurrency."""
import json
import re
import threading
import time
from datetime import timedelta
from unittest import mock, skipUnless

import razorpay
import requests
from django.contrib.auth.models import Permission, User
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .booking import create_booking, recover_pending_emails
from . import analytics
from .models import (
    BULK_PREFIX, Booking, City, Genre, Language, Movie, Payment, Screen, SeatHold, Show, Theater,
)
from .payments import cancel_booking, confirm_payment, start_payment
from .scheduling import ScreenSchedule
from .seats import BookingError, hold_seats, release_seats
from .services import recommend_movies
from .tasks import send_ticket_email
from .test_razorpay import CONFIG, KEY_SECRET, FakeRazorpay, sign
from .test_seats import QUEUE, expire, make_show


class FakeGatewayCase:
    """Shared set-up: a fake Razorpay and helpers to take a payment all the way to "paid"."""

    def setUp(self):
        self.fake = FakeRazorpay()
        patcher = mock.patch.object(
            razorpay.Client, "request", new=lambda client, method, path, **o: self.fake.request(method, path, **o)
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        queue = mock.patch(QUEUE)
        queue.start()
        self.addCleanup(queue.stop)
        self.client.force_login(self.asha)
        self.book_url = reverse("book_show", args=[self.show.pk])
        self.checkout_url = reverse("checkout", args=[self.show.pk])

    def pay(self, seats=("A1", "A2")):
        self.client.post(self.book_url, {"seats": list(seats)})
        self.response = self.client.post(self.checkout_url, {"email": "asha@example.com"})
        return Payment.objects.latest("pk")

    def paid_booking(self, seats=("A1", "A2")):
        payment = self.pay(seats)
        self.fake.add_payment(payment.order_id, pay_id="pay_test_1")
        self.client.post(reverse("payment_verify", args=[payment.pk]), {
            "razorpay_order_id": payment.order_id, "razorpay_payment_id": "pay_test_1",
            "razorpay_signature": sign(f"{payment.order_id}|pay_test_1", KEY_SECRET),
        })
        payment.refresh_from_db()
        return payment


@override_settings(SITE_URL="http://testserver", **CONFIG)
class StrictHoldTests(FakeGatewayCase, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.show = make_show()
        cls.asha = User.objects.create_user("asha", email="asha@example.com")

    def test_paying_does_not_extend_the_two_minute_hold(self):
        payment = self.pay()
        hold = SeatHold.objects.filter(user=self.asha).first()
        self.assertLess(hold.expires_at, timezone.now() + timedelta(seconds=125))
        self.assertEqual(payment.expires_at, hold.expires_at)
        page = self.client.get(reverse("payment_pay", args=[payment.pk]))
        timeout = json.loads(re.search(r'"timeout": (\d+)', page.content.decode()).group(1))
        self.assertLessEqual(timeout, 120)  # Razorpay's window closes with the hold

    def test_pay_is_refused_when_the_hold_is_about_to_end(self):
        self.client.post(self.book_url, {"seats": ["A1"]})
        SeatHold.objects.filter(user=self.asha).update(expires_at=timezone.now() + timedelta(seconds=5))
        response = self.client.post(self.checkout_url, {"email": "asha@example.com"}, follow=True)
        self.assertContains(response, "about to end")
        self.assertFalse(Payment.objects.exists())

    def test_pay_page_after_the_hold_ended_releases_the_seats(self):
        payment = self.pay()
        expire(self.asha)
        response = self.client.get(reverse("payment_pay", args=[payment.pk]), follow=True)
        self.assertContains(response, "2-minute seat hold ended")
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.EXPIRED)
        self.assertFalse(SeatHold.objects.exists())

    def test_choosing_other_seats_in_a_second_tab_closes_the_waiting_payment(self):
        payment = self.pay(("A1", "A2"))
        self.client.post(self.book_url, {"seats": ["B1"]})  # the "second tab"
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CANCELLED)
        self.assertEqual(set(SeatHold.objects.values_list("label", flat=True)), {"B1"})

    def test_asking_for_the_same_seats_again_keeps_the_payment(self):
        payment = self.pay(("A1", "A2"))
        self.client.post(self.book_url, {"seats": ["A1", "A2"]})
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CREATED)

    def test_cancel_then_start_again_is_allowed_by_the_one_pending_rule(self):
        first = self.pay()
        self.client.post(reverse("payment_cancel", args=[first.pk]))
        second = self.pay()  # the cancelled payment no longer counts as pending
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(Payment.objects.filter(status=Payment.Status.CREATED).count(), 1)

    def test_releasing_the_seats_cancels_the_waiting_payment(self):
        payment = self.pay()
        release_seats(self.asha, self.show)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CANCELLED)


@override_settings(SITE_URL="http://testserver", **CONFIG)
class FailedAttemptIdTests(FakeGatewayCase, TestCase):
    """A failed Razorpay attempt keeps its pay_... ID even when no webhook can arrive (laptop)."""

    @classmethod
    def setUpTestData(cls):
        cls.show = make_show()
        cls.asha = User.objects.create_user("asha", email="asha@example.com")

    def report(self, payment, pay_id, reason="You've entered an incorrect OTP"):
        return self.client.post(
            reverse("payment_failed", args=[payment.pk]), {"reason": reason, "payment_id": pay_id}
        )

    def test_the_id_reported_by_the_payment_window_is_saved_after_razorpay_confirms_it(self):
        payment = self.pay()
        self.fake.add_payment(payment.order_id, status="created", pay_id="pay_FailedOne1")  # Razorpay still says "created"
        self.assertEqual(self.report(payment, "pay_FailedOne1").json(), {"status": "failed"})
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.FAILED)
        attempt = payment.attempts.get()
        self.assertEqual((attempt.gateway_payment_id, attempt.status), ("pay_FailedOne1", "failed"))
        self.assertIn("incorrect OTP", attempt.failure_reason)
        self.assertEqual(payment.shown_transaction_id, "pay_FailedOne1")
        self.assertIsNone(payment.transaction_id)  # the transaction ID of a PAID payment stays empty

    def test_an_id_from_another_order_or_a_made_up_id_is_never_saved(self):
        payment = self.pay()
        self.fake.add_payment("order_somebody_else", status="failed", pay_id="pay_Other00001", amount=100)
        self.report(payment, "pay_Other00001")
        self.report(payment, "not-a-payment-id")
        self.assertFalse(payment.attempts.exists())

    def test_a_reported_attempt_that_razorpay_says_is_paid_is_booked_not_recorded_as_failed(self):
        payment = self.pay()
        self.fake.add_payment(payment.order_id, status="captured", pay_id="pay_ReallyPaid1")
        self.report(payment, "pay_ReallyPaid1")
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertEqual(Booking.objects.count(), 1)

    def test_the_profile_check_saves_attempts_razorpay_still_lists_as_created(self):
        payment = self.pay()
        self.fake.add_payment(payment.order_id, status="created", pay_id="pay_Abandoned1")
        self.client.get(reverse("profile"))  # asks Razorpay about the order
        self.assertEqual(list(payment.attempts.values_list("gateway_payment_id", "status")), [("pay_Abandoned1", "created")])

    def test_profile_and_admin_show_the_failed_transaction_id(self):
        payment = self.pay()
        self.fake.add_payment(payment.order_id, status="failed", pay_id="pay_FailedTwo2")
        self.report(payment, "pay_FailedTwo2")
        self.assertContains(self.client.get(reverse("profile")), "pay_FailedTwo2")
        admin = User.objects.create_superuser("boss", password="x")
        self.client.force_login(admin)
        self.assertContains(self.client.get(reverse("admin:movies_payment_changelist")), "pay_FailedTwo2")


@override_settings(SITE_URL="http://testserver", **CONFIG)
class CustomerCancellationTests(FakeGatewayCase, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.show = make_show()
        cls.asha = User.objects.create_user("asha", email="asha@example.com")
        cls.ben = User.objects.create_user("ben", email="ben@example.com")

    def cancel(self, booking, client=None):
        return (client or self.client).post(reverse("cancel_my_booking", args=[booking.reference]), follow=True)

    def start_in(self, minutes):
        Show.objects.filter(pk=self.show.pk).update(start_time=timezone.now() + timedelta(minutes=minutes))

    def test_customer_can_cancel_well_before_the_show_and_is_refunded_through_razorpay(self):
        booking = self.paid_booking().booking
        self.assertContains(self.client.get(reverse("booking_history")), "Cancel booking")
        response = self.cancel(booking)
        self.assertContains(response, "refund was sent")
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CANCELLED)
        self.assertEqual(len(self.fake.refunds()), 1)
        self.assertEqual(self.fake.refunds()[0][2]["amount"], 30000)

    def test_cancelling_inside_the_cutoff_is_refused_on_the_server(self):
        booking = self.paid_booking().booking
        self.start_in(20)  # the cutoff is 30 minutes
        self.assertNotContains(self.client.get(reverse("booking_history")), "Cancel booking")
        self.assertContains(self.cancel(booking), "Too late to cancel")
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)
        self.assertEqual(self.fake.refunds(), [])

    def test_the_cutoff_is_exactly_thirty_minutes(self):
        booking = self.paid_booking().booking
        self.start_in(31)
        booking = Booking.objects.get(pk=booking.pk)
        self.assertTrue(booking.can_cancel)
        self.start_in(29)
        self.assertFalse(Booking.objects.get(pk=booking.pk).can_cancel)

    def test_nobody_can_cancel_someone_elses_booking(self):
        booking = self.paid_booking().booking
        other = Client()
        other.force_login(self.ben)
        self.assertEqual(other.post(reverse("cancel_my_booking", args=[booking.reference])).status_code, 404)
        self.assertEqual(self.client.get(reverse("cancel_my_booking", args=[booking.reference])).status_code, 405)

    def test_if_razorpay_fails_the_booking_stays_and_the_customer_is_told(self):
        booking = self.paid_booking().booking
        self.fake.fail_with = requests.exceptions.ConnectionError("down")
        self.assertContains(self.cancel(booking), "was NOT cancelled")
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)

    def test_the_ticket_and_the_email_state_the_cancellation_rule(self):
        from .tickets import cancellation_note
        booking = self.paid_booking().booking
        note = cancellation_note(booking)
        self.assertIn("30 minutes before the show starts", note)
        self.assertIn(timezone.localtime(booking.cancel_deadline).strftime("%d %b %Y"), note)
        send_ticket_email.apply(args=[booking.pk])
        self.assertIn("30 minutes before the show starts", mail.outbox[0].body)


@override_settings(SITE_URL="http://testserver", **CONFIG)
class RealRefundTests(FakeGatewayCase, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.show = make_show()
        cls.asha = User.objects.create_user("asha", email="asha@example.com")
        cls.admin = User.objects.create_superuser("boss", password="x")

    def cancel_in_admin(self, booking):
        admin_client = Client()
        admin_client.force_login(self.admin)
        return admin_client.post(
            reverse("admin:movies_booking_changelist"),
            {"action": "cancel_and_refund", "_selected_action": [booking.pk]}, follow=True,
        )

    def test_admin_cancellation_refunds_through_razorpay(self):
        payment = self.paid_booking()
        booking = payment.booking
        response = self.cancel_in_admin(booking)
        self.assertContains(response, "rfnd_test_1")
        booking.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CANCELLED)
        self.assertEqual(booking.refund_amount, booking.amount)
        self.assertEqual((payment.status, payment.refund_id), (Payment.Status.REFUNDED, "rfnd_test_1"))
        self.assertIsNotNone(payment.refunded_at)
        refund = self.fake.refunds()[0]
        self.assertEqual(refund[1], "/v1/payments/pay_test_1/refund")
        self.assertEqual(refund[2]["amount"], 30000)  # the full amount paid, in paise
        self.assertFalse(booking.seats.exists())  # seats are free again

    def test_failed_refund_does_not_cancel_the_booking(self):
        payment = self.paid_booking()
        self.fake.fail_with = requests.exceptions.ConnectionError("down")
        response = self.cancel_in_admin(payment.booking)
        self.assertContains(response, "was NOT cancelled")
        payment.refresh_from_db()
        payment.booking.refresh_from_db()
        self.assertEqual(payment.booking.status, Booking.Status.CONFIRMED)
        self.assertEqual(payment.booking.refund_amount, 0)
        self.assertEqual((payment.status, payment.refund_id), (Payment.Status.PAID, None))

    def test_cancelling_twice_refunds_once(self):
        payment = self.paid_booking()
        self.cancel_in_admin(payment.booking)
        self.cancel_in_admin(payment.booking)
        self.assertEqual(len(self.fake.refunds()), 1)

    def test_booking_without_a_razorpay_payment_is_cancelled_in_the_database_only(self):
        booking = Booking.objects.create(user=self.asha, show=self.show, seat_count=1, payment_reference="TEST-ABC")
        response = self.cancel_in_admin(booking)
        self.assertContains(response, "only the database was updated")
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CANCELLED)
        self.assertEqual(self.fake.refunds(), [])

    def test_status_cannot_be_edited_by_hand_in_the_booking_form(self):
        from django.contrib import admin
        self.assertIn("status", admin.site._registry[Booking].readonly_fields)

    def test_refund_already_done_at_razorpay_is_recognised(self):
        payment = self.paid_booking()
        original = self.fake.request

        def refuse(method, path, **options):
            if path.endswith("/refund"):
                raise razorpay.errors.BadRequestError("The payment has been fully refunded already")
            if path.endswith("/refunds"):
                return {"items": [{"id": "rfnd_old"}]}
            return original(method, path, **options)

        self.fake.request = refuse
        booking, refund_id = cancel_booking(payment.booking_id, __import__("movies.razorpay_gateway", fromlist=["x"]).refund_payment)
        self.assertEqual(refund_id, "rfnd_old")
        self.assertEqual(booking.status, Booking.Status.CANCELLED)


class OverlappingShowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.show = make_show()
        cls.show.movie.duration_minutes = 120
        cls.show.movie.save()
        cls.other_screen = Screen.objects.create(theater=cls.show.screen.theater, name="Screen 2")

    def new_show(self, minutes_after, screen=None):
        return Show(
            movie=self.show.movie, screen=screen or self.show.screen,
            start_time=self.show.start_time + timedelta(minutes=minutes_after), price=100,
        )

    def test_a_show_that_starts_while_another_plays_is_refused(self):
        with self.assertRaisesMessage(ValidationError, "already used"):
            self.new_show(60).full_clean()
        with self.assertRaises(ValidationError):
            self.new_show(0).full_clean()  # exactly the same time

    def test_a_show_after_the_end_or_on_another_screen_is_allowed(self):
        self.new_show(120 + 15).full_clean()  # film + 15 minutes of cleaning
        self.new_show(30, screen=self.other_screen).full_clean()

    def test_editing_a_show_does_not_clash_with_itself(self):
        self.show.full_clean()

    def test_the_admin_form_refuses_an_overlapping_show(self):
        admin_user = User.objects.create_superuser("boss", password="x")
        self.client.force_login(admin_user)
        start = timezone.localtime(self.show.start_time + timedelta(minutes=30))
        response = self.client.post(reverse("admin:movies_show_add"), {
            "movie": self.show.movie.pk, "screen": self.show.screen.pk, "price": "100",
            "start_time_0": start.strftime("%Y-%m-%d"), "start_time_1": start.strftime("%H:%M:%S"),
        })
        self.assertContains(response, "already used")
        self.assertEqual(Show.objects.count(), 1)

    def test_generated_shows_never_overlap(self):
        schedule = ScreenSchedule(timezone.now())
        self.assertFalse(schedule.reserve(self.show.screen, self.show.start_time + timedelta(minutes=10), self.show.movie))
        self.assertTrue(schedule.reserve(self.other_screen, self.show.start_time, self.show.movie))
        self.assertFalse(schedule.reserve(self.other_screen, self.show.start_time, self.show.movie))

    def test_migration_removes_unbooked_overlaps_but_keeps_booked_shows(self):
        from importlib import import_module
        from django.apps import apps

        clash_free = self.new_show(60)
        clash_free.save()
        clash_booked = self.new_show(90)
        clash_booked.save()
        Booking.objects.create(user=User.objects.create_user("b"), show=clash_booked, seat_count=1)
        import_module("movies.migrations.0015_strict_hold_refunds_checkin").remove_overlapping_future_shows(apps, None)
        self.assertTrue(Show.objects.filter(pk=self.show.pk).exists())  # the first show stays
        self.assertFalse(Show.objects.filter(pk=clash_free.pk).exists())
        self.assertTrue(Show.objects.filter(pk=clash_booked.pk).exists())  # has a booking: never deleted


@override_settings(SITE_URL="http://testserver")
class EmailRecoveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.show = make_show()
        cls.user = User.objects.create_user("asha", email="asha@example.com")

    def setUp(self):
        cache.clear()

    def lost_booking(self, minutes=5, attempts=0):
        with mock.patch(QUEUE):
            booking = create_booking(self.user, self.show, ["A1"], "asha@example.com")
        Booking.objects.filter(pk=booking.pk).update(
            created_at=timezone.now() - timedelta(minutes=minutes), email_attempts=attempts
        )
        return booking

    def test_a_pending_email_that_never_reached_the_worker_is_queued_again(self):
        booking = self.lost_booking()
        with mock.patch(QUEUE) as queue:
            self.assertEqual(recover_pending_emails(force=True), 1)
        queue.assert_called_once_with(args=[booking.pk], retry=False)

    def test_fresh_bookings_and_bookings_with_a_retry_waiting_are_left_alone(self):
        self.lost_booking(minutes=0)
        with mock.patch(QUEUE) as queue:
            self.assertEqual(recover_pending_emails(force=True), 0)
        Booking.objects.all().delete()
        self.lost_booking(attempts=1)  # Celery already tried and has a retry waiting
        with mock.patch(QUEUE) as queue:
            self.assertEqual(recover_pending_emails(force=True), 0)
        queue.assert_not_called()

    def test_if_the_queue_is_still_down_nothing_breaks_and_the_booking_stays_pending(self):
        booking = self.lost_booking()
        with mock.patch(QUEUE, side_effect=OSError("redis is down")):
            self.assertEqual(recover_pending_emails(force=True), 0)
        booking.refresh_from_db()
        self.assertEqual(booking.email_status, Booking.EmailStatus.PENDING)

    def test_opening_the_bookings_page_recovers_lost_emails(self):
        self.lost_booking()
        self.client.force_login(self.user)
        with mock.patch(QUEUE) as queue:
            self.client.get(reverse("booking_history"))
        queue.assert_called_once()

    def test_the_same_ticket_is_never_emailed_twice(self):
        booking = self.lost_booking()
        send_ticket_email.apply(args=[booking.pk])
        send_ticket_email.apply(args=[booking.pk])  # e.g. the original task AND the recovery task
        self.assertEqual(len(mail.outbox), 1)
        booking.refresh_from_db()
        self.assertEqual(booking.email_status, Booking.EmailStatus.SENT)


class SmallFixTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.show = make_show()
        cls.user = User.objects.create_user("asha", email="asha@example.com")
        cls.admin = User.objects.create_superuser("boss", password="x")

    def test_recommendations_never_include_any_movie_already_booked(self):
        drama = Genre.objects.create(name="Drama")
        english = Language.objects.get(name="English")
        booked = []
        for number in range(25):  # more than the 20 most recent bookings that used to be excluded
            movie = Movie.objects.create(title=f"Booked {number}", language=english, release_date=timezone.localdate())
            movie.genres.add(drama)
            show = Show.objects.create(movie=movie, screen=self.show.screen, start_time=self.show.start_time, price=100)
            Booking.objects.create(user=self.user, show=show, seat_count=1)
            booked.append(movie.pk)
        fresh = Movie.objects.create(title="Fresh", language=english, release_date=timezone.localdate())
        fresh.genres.add(drama)
        picks = [movie.pk for movie in recommend_movies(self.user, limit=30)]
        self.assertFalse(set(picks) & set(booked))
        self.assertIn(fresh.pk, picks)

    def test_movie_page_lists_every_upcoming_show_not_just_thirty(self):
        Show.objects.bulk_create(
            Show(movie=self.show.movie, screen=self.show.screen,
                 start_time=self.show.start_time + timedelta(days=n), price=100)
            for n in range(1, 40)
        )
        response = self.client.get(reverse("movie_detail", args=[self.show.movie.pk]))
        self.assertEqual(len(response.context["shows"]), 40)

    def make_bulk(self, count, prefix):
        Booking.objects.bulk_create(
            Booking(user=self.user, show=self.show, seat_count=1, amount=100, reference=f"{prefix}{n}",
                    verification_token=f"{prefix}tok{n}", payment_reference=f"{prefix}{n}")
            for n in range(count)
        )

    def dashboard(self, data):
        today = timezone.localdate()
        self.client.force_login(self.admin)
        return self.client.get(reverse("dashboard"), {"start": today, "end": today, "period": "day", "data": data})

    def test_dashboard_can_hide_generated_test_data(self):
        self.make_bulk(5, BULK_PREFIX)
        self.make_bulk(2, "pay_")
        self.assertEqual(self.dashboard("all").context["summary"]["bookings"], 7)
        real = self.dashboard("real").context["summary"]
        self.assertEqual((real["bookings"], real["revenue"]), (2, 200))
        self.assertEqual(self.dashboard("real").context["movies"][0]["bookings"], 2)

    def test_real_only_occupancy_does_not_count_generated_shows(self):
        """Generated shows must not add seats to 'offered', or real occupancy looks artificially low."""
        today = timezone.localdate()
        show = self.show  # a real show today, with one real booking
        Show.objects.filter(pk=show.pk).update(start_time=timezone.now() + timedelta(hours=2))
        Booking.objects.create(user=self.user, show=show, seat_count=4, amount=100, payment_reference="pay_real")
        generated = Show.objects.create(
            movie=show.movie, screen=show.screen, start_time=timezone.now() + timedelta(hours=10), price=100
        )
        Booking.objects.create(user=self.user, show=generated, seat_count=1, amount=100, payment_reference=BULK_PREFIX + "1")
        with analytics.data_scope(False):
            everything = analytics.occupancy(today, today + timedelta(days=1))[0]
        with analytics.data_scope(True):
            real = analytics.occupancy(today, today + timedelta(days=1))[0]
        self.assertEqual(everything["seats"], 80)  # two shows
        self.assertEqual((real["shows"], real["seats"], real["sold"]), (1, 40, 4))
        self.assertEqual(real["percent"], 10.0)

    def test_csv_export_streams_every_row_in_chunks(self):
        self.make_bulk(2105, "pay_")  # more than one 2000-row chunk
        today = timezone.localdate()
        self.client.force_login(self.admin)
        response = self.client.get(reverse("export_csv"), {"start": today, "end": today, "period": "day", "report": "bookings"})
        lines = b"".join(response.streaming_content).decode().strip().splitlines()
        self.assertEqual(len(lines), 2106)  # header + every booking, none repeated or lost
        self.assertEqual(len({line.split(",")[0] for line in lines[1:]}), 2105)

    def test_deleting_generated_data_never_removes_a_real_account(self):
        real = User.objects.create_user("bulk_user_real", password="secret-pass")  # usable password
        generated = User.objects.create(username="bulk_user_1", password="!unusable")
        call_command("seed_bulk_bookings", "--delete", stdout=mock.MagicMock())
        self.assertTrue(User.objects.filter(pk=real.pk).exists())
        self.assertFalse(User.objects.filter(pk=generated.pk).exists())

    def test_old_booking_with_amount_zero_prints_the_show_price(self):
        from .tickets import ticket_details
        with mock.patch(QUEUE):
            booking = create_booking(self.user, self.show, ["A1", "A2"], "asha@example.com")
        Booking.objects.filter(pk=booking.pk).update(amount=0)  # saved before amounts were stored
        booking.refresh_from_db()
        self.assertIn(("Amount", "Rs. 300.00"), ticket_details(booking))

    def test_ticket_pdf_is_built_with_the_branded_layout(self):
        with mock.patch(QUEUE):
            booking = create_booking(self.user, self.show, ["A1"], "asha@example.com", amount=123)
        from .tickets import build_ticket_pdf
        pdf = build_ticket_pdf(booking)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertGreater(len(pdf), 1500)


class QrEntryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.show = make_show()
        cls.user = User.objects.create_user("asha", email="asha@example.com")
        with mock.patch(QUEUE):
            cls.booking = create_booking(cls.user, cls.show, ["A1"], "asha@example.com")
        cls.url = reverse("check_in_ticket", args=[cls.booking.verification_token])
        cls.verify_url = reverse("verify_ticket", args=[cls.booking.verification_token])
        cls.staff = User.objects.create_user("gate", is_staff=True)
        cls.staff.user_permissions.add(Permission.objects.get(codename="change_booking"))

    def test_staff_can_mark_a_ticket_as_used_once(self):
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(self.verify_url), "Mark as entered")
        self.assertContains(self.client.post(self.url, follow=True), "Entry recorded")
        self.booking.refresh_from_db()
        self.assertIsNotNone(self.booking.checked_in_at)
        first = self.booking.checked_in_at
        self.assertContains(self.client.post(self.url, follow=True), "already used")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.checked_in_at, first)  # the first entry time is kept
        self.assertContains(self.client.get(self.verify_url), "Already used")

    def test_customers_and_visitors_cannot_mark_tickets_as_used(self):
        self.assertEqual(self.client.post(self.url).status_code, 302)  # logged out: sent to login
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(self.url).status_code, 403)
        self.assertNotContains(self.client.get(self.verify_url), "Mark as entered")
        self.booking.refresh_from_db()
        self.assertIsNone(self.booking.checked_in_at)

    def test_a_cancelled_booking_cannot_be_used(self):
        self.booking.status = Booking.Status.CANCELLED
        self.booking.save()
        self.client.force_login(self.staff)
        self.assertContains(self.client.post(self.url, follow=True), "cancelled")
        self.booking.refresh_from_db()
        self.assertIsNone(self.booking.checked_in_at)


@skipUnless(connection.vendor == "postgresql", "real parallel requests need PostgreSQL")
@override_settings(SITE_URL="http://testserver", **CONFIG)
class PaymentConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.show = make_show()
        self.asha = User.objects.create_user("asha", email="asha@example.com")
        self.ben = User.objects.create_user("ben", email="ben@example.com")
        self.fake = FakeRazorpay()
        patcher = mock.patch.object(
            razorpay.Client, "request", new=lambda client, method, path, **o: self.fake.request(method, path, **o)
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        queue = mock.patch(QUEUE)
        queue.start()
        self.addCleanup(queue.stop)

    def run_threads(self, targets):
        errors, results = [], []

        def wrap(target):
            def run():
                try:
                    results.append(target())
                except Exception as error:  # reported by the test below
                    errors.append(error)
                finally:
                    connection.close()
            return run

        threads = [threading.Thread(target=wrap(target)) for target in targets]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertFalse([t for t in threads if t.is_alive()], "a thread is stuck: possible deadlock")
        return results, errors

    def test_eight_simultaneous_starts_make_exactly_one_pending_payment(self):
        hold_seats(self.asha, self.show, ["A1", "A2"])
        results, errors = self.run_threads([lambda: start_payment(self.asha, self.show, "a@example.com")] * 8)
        self.assertEqual(errors, [])
        self.assertEqual(Payment.objects.filter(status=Payment.Status.CREATED).count(), 1)
        self.assertEqual(len({payment.pk for payment, _ in results}), 1)

    def test_two_simultaneous_checkout_posts_create_one_razorpay_order(self):
        hold_seats(self.asha, self.show, ["A1"])
        real_request = self.fake.request

        def slow_request(method, path, **options):
            if path == "/v1/orders":
                time.sleep(0.3)  # Razorpay takes a moment, so the clicks really overlap
            return real_request(method, path, **options)

        self.fake.request = slow_request

        def click():
            client = Client()
            client.force_login(self.asha)
            return client.post(reverse("checkout", args=[self.show.pk]), {"email": "a@example.com"})

        results, errors = self.run_threads([click] * 4)
        self.assertEqual(errors, [])
        self.assertEqual({response.status_code for response in results}, {302})
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(len(self.fake.orders), 1)  # only one order was ever created at Razorpay
        self.assertEqual(Payment.objects.get().order_id, "order_test_1")

    def test_confirmations_and_new_payments_at_the_same_time_do_not_deadlock(self):
        hold_seats(self.asha, self.show, ["A1", "A2"])
        payment, _ = start_payment(self.asha, self.show, "a@example.com")
        hold_seats(self.ben, self.show, ["B1"])
        targets = [lambda: confirm_payment(payment.pk, "pay_x", refund=lambda p: None)] * 8
        targets += [lambda: start_payment(self.ben, self.show, "b@example.com")] * 3
        results, errors = self.run_threads(targets)
        self.assertEqual(errors, [])
        self.assertEqual(Booking.objects.filter(user=self.asha).count(), 1)  # one booking, no duplicates
        self.assertEqual(Payment.objects.filter(user=self.ben, status=Payment.Status.CREATED).count(), 1)
