"""Creating a booking and queueing its ticket email."""
import logging
import secrets

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import BookedSeat, Booking

logger = logging.getLogger(__name__)

# Every screen has rows A-E with 8 seats each.
SEAT_ROWS = [[f"{row}{number}" for number in range(1, 9)] for row in "ABCDE"]
SEAT_CHOICES = [(label, label) for row in SEAT_ROWS for label in row]
VALID_SEATS = {label for label, _ in SEAT_CHOICES}
MAX_SEATS = 8


class BookingError(Exception):
    """A problem the user can be told about."""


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


def create_booking(user, show, seat_labels, email):
    seats = sorted(set(seat_labels))
    if not seats or len(seats) > MAX_SEATS or not set(seats) <= VALID_SEATS:
        raise BookingError(f"Choose between 1 and {MAX_SEATS} valid seats.")
    if show.start_time <= timezone.now():
        raise BookingError("This show has already started.")

    try:
        with transaction.atomic():  # either everything is saved or nothing
            booking = Booking.objects.create(
                user=user,
                show=show,
                seat_count=len(seats),
                email=email,
                email_status=Booking.EmailStatus.PENDING,
                # Placeholder until a real payment gateway is added in Task 4.
                payment_reference="TEST-" + secrets.token_hex(6).upper(),
            )
            BookedSeat.objects.bulk_create(BookedSeat(booking=booking, show=show, label=s) for s in seats)
            # Queue only after the booking is really saved.
            transaction.on_commit(lambda: queue_ticket_email(booking.pk))
    except IntegrityError:
        raise BookingError("One of those seats was just booked. Please choose again.")
    return booking
