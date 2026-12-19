"""Creating a booking and queueing its ticket email."""
import logging
import secrets

from django.db import IntegrityError, transaction
from .models import BookedSeat, Booking, SeatHold
from .seats import BookingError, check_free, check_request, lock_show

logger = logging.getLogger(__name__)

def queue_ticket_email(booking_id):
    """Hand the email to Celery. Never lets a queue problem break the booking."""
    from .tasks import send_ticket_email

    try:
        send_ticket_email.apply_async(args=[booking_id], retry=False)
        return True
    except Exception:
        # The booking stays "pending"; send later with: python manage.py resend_tickets
        logger.exception("Could not queue the ticket email for booking %s", booking_id)
        return False


def create_booking(user, show, seat_labels, email, payment_reference=None, amount=None):
    """Save a confirmed booking. Task 4 calls this only after Razorpay confirms the payment.

    amount is what the customer really paid. If it is not given (older tests), the current show price is used.
    """
    seats = sorted(set(seat_labels))
    check_request(show, seats)

    try:
        with transaction.atomic():  # either everything is saved or nothing
            lock_show(show)
            check_free(user, show, seats)
            booking = Booking.objects.create(
                user=user,
                show=show,
                seat_count=len(seats),
                amount=amount if amount is not None else show.price * len(seats),
                email=email,
                email_status=Booking.EmailStatus.PENDING,
                # The Razorpay payment ID (transaction ID). "TEST-..." is only used by older tests.
                payment_reference=payment_reference or "TEST-" + secrets.token_hex(6).upper(),
            )
            BookedSeat.objects.bulk_create(BookedSeat(booking=booking, show=show, label=s) for s in seats)
            SeatHold.objects.filter(show=show, user=user, label__in=seats).delete()
            # Queue only after the booking is really saved.
            transaction.on_commit(lambda: queue_ticket_email(booking.pk))
    except IntegrityError:
        raise BookingError("One of those seats was just booked. Please choose again.")
    return booking


def confirm_hold(user, show, email):
    """Turn held seats straight into a booking WITHOUT payment. Only the old tests use this.

    The website no longer calls it: payment_views.py and payments.py book after the payment is verified.
    """
    with transaction.atomic():
        lock_show(show)
        seats = list(SeatHold.objects.filter(show=show, user=user).values_list("label", flat=True))
        if not seats:
            raise BookingError(
                "Your seat hold has ended. If you already confirmed, check My bookings; "
                "otherwise choose seats again."
            )
        return create_booking(user, show, seats, email)
