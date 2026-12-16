"""Task 2 tests: booking, PDF ticket, email retries, downloads and verification."""
from datetime import timedelta
from smtplib import SMTPException
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .booking import BookingError, create_booking
from .models import BookedSeat, Booking, City, Genre, Language, Movie, Payment, Screen, Show, Theater
from .payments import confirm_payment
from .tasks import send_ticket_email
from .tickets import build_ticket_pdf, ticket_details, verification_url

QUEUE = "movies.tasks.send_ticket_email.apply_async"


class TicketTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        movie = Movie.objects.create(
            title="Fire & <Ice>", language=Language.objects.create(name="English"), release_date=timezone.localdate()
        )
        movie.genres.add(Genre.objects.create(name="Drama"))
        theater = Theater.objects.create(name="Harbour", city=City.objects.create(name="Kochi"))
        cls.screen = Screen.objects.create(theater=theater, name="Screen 1")
        cls.show = Show.objects.create(
            movie=movie, screen=cls.screen, start_time=timezone.now() + timedelta(days=1), price=150
        )
        cls.user = User.objects.create_user("buyer", email="buyer@example.com")
        cls.other = User.objects.create_user("other")

    def book(self, seats=("A1", "A2")):
        return create_booking(self.user, self.show, seats, "buyer@example.com")

    def test_booking_queues_email_only_after_saving(self):
        with mock.patch(QUEUE) as queue:
            with self.captureOnCommitCallbacks(execute=True):
                booking = self.book()
                queue.assert_not_called()
        queue.assert_called_once_with(args=[booking.pk], retry=False)
        self.assertTrue(booking.reference.startswith("BK"))
        self.assertTrue(booking.payment_reference.startswith("TEST-"))
        self.assertEqual(booking.seats.count(), 2)

    def test_booking_survives_a_broken_queue(self):
        with mock.patch(QUEUE, side_effect=OSError("redis is down")), self.assertLogs("movies.booking"):
            with self.captureOnCommitCallbacks(execute=True):
                booking = self.book()
        booking.refresh_from_db()
        self.assertEqual(booking.email_status, Booking.EmailStatus.PENDING)

    def test_same_seat_cannot_be_sold_twice(self):
        self.book(["A1"])
        with self.assertRaises(BookingError):
            self.book(["A1", "B1"])
        self.assertEqual(Booking.objects.count(), 1)
        self.assertFalse(BookedSeat.objects.filter(label="B1").exists())

    def test_invalid_requests_are_rejected(self):
        for seats in ([], ["Z9"], [f"A{n}" for n in range(1, 9)] + ["B1"]):
            with self.assertRaises(BookingError):
                self.book(seats)
        old = Show.objects.create(
            movie=self.show.movie, screen=self.screen, start_time=timezone.now() - timedelta(hours=1), price=100
        )
        with self.assertRaises(BookingError):
            create_booking(self.user, old, ["A1"], "buyer@example.com")

    def test_ticket_has_every_required_detail(self):
        booking = self.book()
        details = dict(ticket_details(booking))
        self.assertEqual(details["Movie"], "Fire & <Ice>")
        self.assertEqual(details["Theater"], "Harbour, Kochi")
        self.assertEqual(details["Screen"], "Screen 1")
        self.assertEqual(details["Seats"], "A1, A2")
        self.assertEqual(details["Booking ID"], booking.reference)
        self.assertEqual(details["Payment reference"], booking.payment_reference)
        self.assertEqual(details["Amount"], "Rs. 300.00")
        self.assertIn("Show timing", details)
        self.assertIn(booking.verification_token, verification_url(booking))
        self.assertTrue(build_ticket_pdf(booking).startswith(b"%PDF"))

    def test_email_is_sent_once_with_pdf(self):
        booking = self.book()
        send_ticket_email.apply(args=[booking.pk])
        send_ticket_email.apply(args=[booking.pk])  # a duplicate task does nothing
        self.assertEqual(len(mail.outbox), 1)
        name, content, mimetype = mail.outbox[0].attachments[0]
        self.assertEqual((name, mimetype), (f"ticket-{booking.reference}.pdf", "application/pdf"))
        booking.refresh_from_db()
        self.assertEqual(booking.email_status, Booking.EmailStatus.SENT)
        self.assertIsNotNone(booking.email_sent_at)

    def test_failed_email_is_retried_until_it_works(self):
        booking = self.book()
        outcomes = [SMTPException("down"), SMTPException("still down"), 1]
        with mock.patch("django.core.mail.EmailMessage.send", side_effect=outcomes) as send:
            send_ticket_email.apply(args=[booking.pk])
        self.assertEqual(send.call_count, 3)
        booking.refresh_from_db()
        self.assertEqual((booking.email_status, booking.email_attempts), (Booking.EmailStatus.SENT, 3))

    def test_email_is_marked_failed_after_all_retries(self):
        booking = self.book()
        with mock.patch("django.core.mail.EmailMessage.send", side_effect=SMTPException("down")) as send:
            send_ticket_email.apply(args=[booking.pk])
        self.assertEqual(send.call_count, 6)  # first try + 5 retries
        booking.refresh_from_db()
        self.assertEqual(booking.email_status, Booking.EmailStatus.FAILED)
        with mock.patch(QUEUE) as queue:
            call_command("resend_tickets", verbosity=0, stdout=mock.Mock())
        queue.assert_called_once()

    def test_only_the_owner_can_download(self):
        booking = self.book()
        url = reverse("download_ticket", args=[booking.reference])
        self.assertEqual(self.client.get(url).status_code, 302)  # must log in
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.user)
        response = self.client.get(url)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("attachment", response["Content-Disposition"])

    def test_history_shows_only_my_bookings(self):
        booking = self.book()
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("booking_history")), booking.reference)
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(reverse("booking_history")), booking.reference)

    def test_verification_and_cancellation(self):
        booking = self.book(["C1"])
        url = reverse("verify_ticket", args=[booking.verification_token])
        self.assertContains(self.client.get(url), "Valid ticket")
        booking.status = Booking.Status.CANCELLED
        booking.save()
        self.assertContains(self.client.get(url), "Not a valid ticket")
        self.assertFalse(booking.seats.exists())  # seat is free again
        self.assertEqual(self.client.get(reverse("verify_ticket", args=["fake"])).status_code, 404)

    def test_booking_through_the_web_page(self):
        self.client.force_login(self.user)
        url = reverse("book_show", args=[self.show.pk])
        self.assertContains(self.client.get(url), 'value="A1"')
        self.assertContains(self.client.post(url, {}), "Choose at least one seat")
        checkout = reverse("checkout", args=[self.show.pk])
        self.assertRedirects(self.client.post(url, {"seats": ["D1", "D2"]}), checkout)
        # Paying now goes through Razorpay (faked here). The seats are booked only after the
        # payment is confirmed. The full flow is tested in test_razorpay.py.
        with override_settings(RAZORPAY_KEY_ID="rzp_test_unit", RAZORPAY_KEY_SECRET="unit_secret"), mock.patch(
            "razorpay.Client.request", return_value={"id": "order_web_1"}
        ):
            response = self.client.post(checkout, {"email": "buyer@example.com"})
        payment = Payment.objects.get()
        self.assertRedirects(response, reverse("payment_pay", args=[payment.pk]))
        self.assertFalse(Booking.objects.exists())
        with mock.patch(QUEUE):
            confirm_payment(payment.pk, "pay_web", refund=mock.Mock())
        self.assertContains(self.client.get(url), "seat booked")
