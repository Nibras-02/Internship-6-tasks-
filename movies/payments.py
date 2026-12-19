"""Task 4: the payment rules, kept apart from Razorpay itself.

Nothing in this file talks to Razorpay, so every rule can be tested without API keys.
The Razorpay calls (create an order, check signatures, refund) live in razorpay_gateway.py
and call these functions.

The life of a Payment:
    start_payment      user clicks Pay: hold stretched, Payment saved as "created"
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

from .models import Payment, PaymentAttempt, SeatHold
from .seats import BookingError, check_request, lock_show


def start_payment(user, show, email):
    """Create a Payment for the user's held seats and stretch the hold to cover it."""
    with transaction.atomic():
        # An older unfinished attempt for the same show is replaced by this one.
        # Its seats stay held, because the new attempt pays for them.
        # (Payment rows are locked before the show row, as everywhere else.)
        old = list(
            Payment.objects.select_for_update().filter(user=user, show=show, status=Payment.Status.CREATED)
        )
        for payment in old:
            payment.status = Payment.Status.CANCELLED
            payment.failure_reason = "Replaced by a new payment attempt."
            payment.save(update_fields=["status", "failure_reason", "updated_at"])

        lock_show(show)  # also deletes expired holds
        seats = sorted(SeatHold.objects.filter(show=show, user=user).values_list("label", flat=True))
        if not seats:
            raise BookingError("Your seat hold has ended. Please choose your seats again.")
        check_request(show, seats)

        SeatHold.objects.filter(show=show, user=user).update(
            expires_at=timezone.now() + timedelta(seconds=settings.PAYMENT_HOLD_SECONDS)
        )
        try:
            with transaction.atomic():  # a savepoint, so a refused insert does not break the outer transaction
                payment = Payment.objects.create(
                    user=user, show=show, seats=seats, email=email, amount=show.price * len(seats),
                    currency=settings.PAYMENT_CURRENCY,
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
            refund(payment)
            payment.status = Payment.Status.REFUNDED
            payment.failure_reason = f"Refunded: {error}"
        payment.save()
    return payment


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
