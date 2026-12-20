"""Task 4: the payment rules, kept apart from Razorpay itself.

Nothing in this file talks to Razorpay, so every rule can be tested without API keys.
The Razorpay calls (create an order, check signatures, refund) live in razorpay_gateway.py
and call these functions.

The life of a Payment:
    start_payment      user clicks Pay: Payment saved as "created". The 2-minute hold is NOT extended.
    confirm_payment    the payment is verified as paid: the Booking is created
    end_payment        payment failed, was cancelled, or was abandoned: seats released

Locking order is always: Payment row first, then the Show row. Using one order
everywhere means two requests can never wait for each other forever (a deadlock).
"""
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .booking import create_booking
from django.db import IntegrityError

from .models import Booking, Payment, PaymentAttempt, SeatHold
from .seats import BookingError, check_request, lock_show


def start_payment(user, show, email):
    """Create a Payment for the user's held seats.

    The hold keeps its original 2-minute deadline. The payment must be finished before it, so
    the Payment remembers that deadline in expires_at.
    """
    with transaction.atomic():
        # (Payment rows are locked before the show row, as everywhere else.)
        waiting = list(
            Payment.objects.select_for_update().filter(user=user, show=show, status=Payment.Status.CREATED)
        )

        lock_show(show)  # also deletes expired holds
        seats = sorted(SeatHold.objects.filter(show=show, user=user).values_list("label", flat=True))
        if not seats:
            raise BookingError("Your seat hold has ended. Please choose your seats again.")
        check_request(show, seats)

        deadline = SeatHold.objects.filter(show=show, user=user).order_by("expires_at").first().expires_at
        if (deadline - timezone.now()).total_seconds() < settings.PAYMENT_MIN_SECONDS:
            raise BookingError("Your seat hold is about to end. Please choose your seats again.")
        # A pending payment for exactly these seats is reused, not duplicated: two clicks (or two
        # browser tabs) get the same payment and the same Razorpay order. A pending payment for other
        # seats is closed, because those seats are no longer held.
        old = []
        for payment in waiting:
            if sorted(payment.seats) == seats:
                if payment.email != email:
                    payment.email = email
                    payment.save(update_fields=["email", "updated_at"])
                return payment, []
            payment.status = Payment.Status.CANCELLED
            payment.failure_reason = "Replaced by a new payment attempt."
            payment.save(update_fields=["status", "failure_reason", "updated_at"])
            old.append(payment)
        try:
            with transaction.atomic():  # a savepoint, so a refused insert does not break the outer transaction
                payment = Payment.objects.create(
                    user=user, show=show, seats=seats, email=email, amount=show.price * len(seats),
                    currency=settings.PAYMENT_CURRENCY, expires_at=deadline,
                )
        except IntegrityError:
            # Two clicks arrived together and the other one won. The database allows only one
            # unfinished payment per user and show, so use that one instead of making a second.
            payment = Payment.objects.filter(user=user, show=show, status=Payment.Status.CREATED).first()
            if payment is None:
                raise
            old = []
    return payment, old


def record_attempt(payment, gateway_payment_id, status, reason=""):
    """Keep the Razorpay transaction ID of an attempt (failed or not). Safe to call again for the same ID."""
    if not gateway_payment_id:
        return None  # Razorpay gave no ID (for example the customer closed the window): never invent one
    attempt, created = PaymentAttempt.objects.get_or_create(
        gateway_payment_id=gateway_payment_id,
        defaults={"payment": payment, "status": status, "failure_reason": (reason or "")[:300]},
    )
    if not created and attempt.status == "failed" and status == "created":
        return attempt  # Razorpay can lag behind the payment window: never turn a known failure back into "created"
    if not created and attempt.payment_id == payment.pk and (attempt.status != status or (reason and not attempt.failure_reason)):
        attempt.status = status
        attempt.failure_reason = (reason or attempt.failure_reason)[:300]
        attempt.save(update_fields=["status", "failure_reason", "updated_at"])
    return attempt


def confirm_payment(payment_id, transaction_id, refund):
    """The payment is verified as paid. Create the booking exactly once.

    refund(payment) must give the money back through Razorpay. It is used only in the
    rare case where the seats were lost before the money arrived.
    Safe to call many times: Razorpay may send the same webhook more than once, and the
    browser's return and the webhook can both arrive.
    """
    with transaction.atomic():
        # select_for_update: a second webhook for the same payment waits here
        # until the first one has finished, then sees status "paid" and stops.
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        if payment.status in (Payment.Status.PAID, Payment.Status.REFUNDED):
            return payment  # duplicate confirmation: nothing new is created

        payment.transaction_id = transaction_id
        payment.paid_at = timezone.now()
        try:
            payment.booking = create_booking(
                payment.user, payment.show, payment.seats, payment.email,
                payment_reference=transaction_id, amount=payment.amount,  # the money really paid
            )
            payment.status = Payment.Status.PAID
            payment.failure_reason = ""
        except BookingError as error:
            # Paid, but the seats are gone (for example the show started). Give the money back.
            # If the refund call fails, the error rolls this transaction back and Razorpay
            # retries the webhook later.
            payment.refund_id = refund(payment) or None
            payment.refunded_at = timezone.now()
            payment.status = Payment.Status.REFUNDED
            payment.failure_reason = f"Refunded: {error}"
        payment.save()
    return payment


def cancel_booking(booking_id, refund):
    """Cancel a confirmed booking, and send the money back through Razorpay if it was paid there.

    refund(payment) calls Razorpay and returns the refund ID. If it fails, the error is raised and
    NOTHING changes: the booking stays confirmed, so the database never says "refunded" when no money moved.
    Bookings with no Razorpay payment (older test data, generated data) are cancelled in the
    database only. Returns (booking, refund_id or None).
    """
    with transaction.atomic():
        payment = Payment.objects.select_for_update().filter(booking_id=booking_id).first()  # Payment first, as everywhere
        booking = Booking.objects.select_for_update().get(pk=booking_id)
        if booking.status != Booking.Status.CONFIRMED:
            return booking, None
        refund_id = None
        if payment is not None and payment.status == Payment.Status.PAID and payment.transaction_id:
            refund_id = refund(payment)
            payment.status = Payment.Status.REFUNDED
            payment.refund_id = refund_id or None
            payment.refunded_at = timezone.now()
            payment.failure_reason = "Refunded: the booking was cancelled."
            payment.save()
        booking.status = Booking.Status.CANCELLED
        booking.save()  # frees the seats; the refund amount is the amount that was paid
    return booking, refund_id


def end_payment(payment_id, status, reason=""):
    """Close an unpaid Payment (failed, cancelled or expired) and release its seats.

    A Payment that is already paid or refunded is never changed.
    """
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        if payment.status != Payment.Status.CREATED:
            return payment

        payment.status = status
        payment.failure_reason = (reason or payment.failure_reason)[:300]
        payment.save(update_fields=["status", "failure_reason", "updated_at"])

        lock_show(payment.show)
        SeatHold.objects.filter(show=payment.show, user=payment.user, label__in=payment.seats).delete()
    return payment


def payment_deadline(payment):
    """When the seats of this payment stop being held (older rows without expires_at: 2 minutes after creation)."""
    return payment.expires_at or payment.created_at + timedelta(seconds=settings.SEAT_HOLD_SECONDS)


def seconds_left(payment):
    return max(0, int((payment_deadline(payment) - timezone.now()).total_seconds()))
