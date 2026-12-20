"""Task 4 tests for the payment rules. No Razorpay keys needed: Razorpay's part is faked."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from .models import BookedSeat, Booking, Payment, SeatHold
from .payments import confirm_payment, end_payment, start_payment
from .seats import BookingError, hold_seats, seat_states
from .test_seats import QUEUE, expire, make_show


class FakeRefund:
    """Stands in for the real Razorpay refund call and remembers what it was asked."""

    def __init__(self):
        self.calls = []

    def __call__(self, payment):
        self.calls.append(payment.pk)


@mock.patch(QUEUE)  # no ticket emails are really queued in these tests
class PaymentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.show = make_show()
        cls.asha = User.objects.create_user("asha", email="asha@example.com")
        cls.ben = User.objects.create_user("ben", email="ben@example.com")

    def pay_start(self, user=None, seats=("A1", "A2")):
        user = user or self.asha
        hold_seats(user, self.show, list(seats))
        payment, _ = start_payment(user, self.show, user.email)
        return payment

    def test_start_records_payment_and_keeps_the_two_minute_hold(self, queue):
        payment = self.pay_start()
        self.assertEqual(payment.status, Payment.Status.CREATED)
        self.assertEqual(payment.seats, ["A1", "A2"])
        self.assertEqual(payment.amount, self.show.price * 2)
        hold = SeatHold.objects.filter(user=self.asha).first()
        self.assertLess(hold.expires_at, timezone.now() + timedelta(seconds=125))  # NOT stretched
        self.assertEqual(payment.expires_at, hold.expires_at)
        self.assertFalse(Booking.objects.exists())  # no booking before payment

    def test_start_without_hold_is_refused(self, queue):
        hold_seats(self.asha, self.show, ["A1"])
        expire(self.asha)
        with self.assertRaises(BookingError):
            start_payment(self.asha, self.show, "asha@example.com")
        self.assertFalse(Payment.objects.exists())

    def test_success_creates_one_booking_with_transaction_id(self, queue):
        payment = self.pay_start()
        payment = confirm_payment(payment.pk, "pay_test_123", refund=FakeRefund())
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertEqual(payment.transaction_id, "pay_test_123")
        self.assertEqual(payment.booking.payment_reference, "pay_test_123")
        self.assertEqual(sorted(payment.booking.seats.values_list("label", flat=True)), ["A1", "A2"])
        self.assertFalse(SeatHold.objects.exists())  # the hold became a booking

    def test_duplicate_webhook_never_creates_second_booking(self, queue):
        payment = self.pay_start()
        refund = FakeRefund()
        with self.captureOnCommitCallbacks(execute=True):  # run "after commit" code too
            for _ in range(3):
                confirm_payment(payment.pk, "pay_test_123", refund=refund)
        self.assertEqual(Booking.objects.count(), 1)
        self.assertEqual(BookedSeat.objects.count(), 2)
        self.assertEqual(refund.calls, [])
        self.assertEqual(queue.call_count, 1)  # one ticket email, not three

    def test_same_transaction_id_cannot_be_stored_twice(self, queue):
        first = confirm_payment(self.pay_start().pk, "pay_same", refund=FakeRefund())
        second = self.pay_start(user=self.ben, seats=("C1",))
        second.transaction_id = first.transaction_id
        with self.assertRaises(IntegrityError), transaction.atomic():  # the unique column refuses it
            second.save()

    def test_payment_after_hold_expired_still_books_free_seats(self, queue):
        payment = self.pay_start()
        expire(self.asha)
        payment = confirm_payment(payment.pk, "pay_late", refund=FakeRefund())
        self.assertEqual(payment.status, Payment.Status.PAID)

    def test_payment_after_seats_taken_is_refunded(self, queue):
        payment = self.pay_start(seats=("A1",))
        expire(self.asha)
        hold_seats(self.ben, self.show, ["A1"])  # Ben takes the free seat
        refund = FakeRefund()
        payment = confirm_payment(payment.pk, "pay_late", refund=refund)
        self.assertEqual(payment.status, Payment.Status.REFUNDED)
        self.assertEqual(refund.calls, [payment.pk])
        self.assertIsNone(payment.booking)
        self.assertFalse(Booking.objects.exists())

    def test_cancel_releases_seats(self, queue):
        payment = self.pay_start()
        end_payment(payment.pk, Payment.Status.CANCELLED, "Cancelled on the Razorpay page.")
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CANCELLED)
        self.assertEqual(seat_states(self.ben, self.show)["reserved"], [])

    def test_second_start_for_the_same_seats_reuses_the_pending_payment(self, queue):
        first = self.pay_start()
        second, replaced = start_payment(self.asha, self.show, "asha@example.com")
        self.assertEqual((second.pk, replaced), (first.pk, []))
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(SeatHold.objects.filter(user=self.asha).count(), 2)

    def test_late_cancel_does_not_undo_a_paid_payment(self, queue):
        payment = self.pay_start()
        confirm_payment(payment.pk, "pay_ok", refund=FakeRefund())
        payment = end_payment(payment.pk, Payment.Status.EXPIRED)
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertEqual(Booking.objects.count(), 1)

    def test_failure_closes_the_payment_and_releases_seats(self, queue):
        payment = self.pay_start()
        payment = end_payment(payment.pk, Payment.Status.FAILED, "Your card was declined.")
        self.assertEqual(payment.status, Payment.Status.FAILED)
        self.assertEqual(payment.failure_reason, "Your card was declined.")
        self.assertFalse(SeatHold.objects.exists())

    def test_customer_retrying_after_a_failure_can_still_succeed_if_seats_are_free(self, queue):
        payment = self.pay_start()
        end_payment(payment.pk, Payment.Status.FAILED, "Your card was declined.")
        payment = confirm_payment(payment.pk, "pay_retry", refund=FakeRefund())
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertEqual(payment.failure_reason, "")

    # Review fixes
    def test_booking_and_ticket_use_the_amount_that_was_paid_even_if_the_price_changes(self, queue):
        from .tickets import ticket_details

        payment = self.pay_start()  # 2 seats at 150 = 300
        self.show.price = 567
        self.show.save()
        payment = confirm_payment(payment.pk, "pay_price", refund=FakeRefund())
        booking = payment.booking
        self.assertEqual(booking.amount, 300)
        self.assertIn(("Amount", "Rs. 300.00"), ticket_details(booking))

    def test_database_allows_only_one_unfinished_payment_per_user_and_show(self, queue):
        first = self.pay_start()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Payment.objects.create(
                user=self.asha, show=self.show, seats=first.seats, amount=first.amount, email="a@example.com"
            )
        # A finished one does not block a new one, and another user is not affected.
        end_payment(first.pk, Payment.Status.CANCELLED)
        self.assertEqual(Payment.objects.filter(status=Payment.Status.CREATED).count(), 0)
        self.pay_start(user=self.ben, seats=("C1",))
        self.assertEqual(Payment.objects.filter(status=Payment.Status.CREATED).count(), 1)

    def test_two_starts_at_the_same_moment_give_one_payment(self, queue):
        """Simulates the race: the other request's payment is not visible to the first look-up."""
        first = self.pay_start()
        with mock.patch.object(Payment.objects, "select_for_update", side_effect=lambda: Payment.objects.none()):
            second, replaced = start_payment(self.asha, self.show, "asha@example.com")
        self.assertEqual(second.pk, first.pk)  # the existing payment is reused, not duplicated
        self.assertEqual(replaced, [])
        self.assertEqual(Payment.objects.filter(status=Payment.Status.CREATED).count(), 1)
