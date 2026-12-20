"""Temporary seat holds.

Rules:
* A held seat belongs to one user for SEAT_HOLD_SECONDS (2 minutes).
* Every change happens in a transaction that first locks the show's row, so two
  requests for the same show take turns instead of racing each other.
* An expired hold counts as free at once. Its row is deleted the next time seats
  of that show are changed, so no background timer is needed.
"""
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Payment, SeatHold, Show

# Every screen has rows A-E with 8 seats each.
SEAT_ROWS = [[f"{row}{number}" for number in range(1, 9)] for row in "ABCDE"]
SEAT_CHOICES = [(label, label) for row in SEAT_ROWS for label in row]
VALID_SEATS = {label for label, _ in SEAT_CHOICES}
MAX_SEATS = 8


class BookingError(Exception):
    """A problem the user can be told about."""


def check_request(show, seats):
    if not seats or len(seats) > MAX_SEATS or not set(seats) <= VALID_SEATS:
        raise BookingError(f"Choose between 1 and {MAX_SEATS} valid seats.")
    if show.start_time <= timezone.now():
        raise BookingError("This show has already started.")


def lock_show(show):
    """Call inside a transaction. Others wanting this show wait until it ends."""
    Show.objects.select_for_update().get(pk=show.pk)
    SeatHold.objects.filter(show=show, expires_at__lte=timezone.now()).delete()


def check_free(user, show, seats):
    """Raise if a seat is sold, or held by somebody else. Call after lock_show."""
    unavailable = set(show.booked_seats.filter(label__in=seats).values_list("label", flat=True))
    unavailable |= set(show.holds.filter(label__in=seats).exclude(user=user).values_list("label", flat=True))
    if unavailable:
        raise BookingError(
            f"Seat {', '.join(sorted(unavailable))} was just taken by someone else. Please choose again."
        )


def cancel_waiting_payments(user, show, keep_seats=None, reason="Your seat selection changed."):
    """Close this user's unpaid payment for the show when its seats are changed or released.

    Call inside a transaction BEFORE lock_show: Payment rows are always locked before the Show row.
    This is what makes a second browser tab safe: choosing other seats there cannot leave a
    payment in the first tab that is still waiting for seats the user no longer holds.
    """
    waiting = list(Payment.objects.select_for_update().filter(user=user, show=show, status=Payment.Status.CREATED))
    for payment in waiting:
        if keep_seats is not None and set(payment.seats) == set(keep_seats):
            continue
        payment.status = Payment.Status.CANCELLED
        payment.failure_reason = reason
        payment.save(update_fields=["status", "failure_reason", "updated_at"])


def hold_seats(user, show, seat_labels):
    """Hold exactly these seats. Also used to change a hold before paying.

    All or nothing: if one seat is unavailable, the earlier hold stays as it was.
    Changing seats keeps the original deadline, so a hold cannot be stretched forever.
    """
    seats = sorted(set(seat_labels))
    check_request(show, seats)
    try:
        with transaction.atomic():
            cancel_waiting_payments(user, show, keep_seats=seats)
            lock_show(show)
            check_free(user, show, seats)
            mine = SeatHold.objects.filter(show=show, user=user)
            first = mine.order_by("expires_at").first()
            expires_at = first.expires_at if first else timezone.now() + timedelta(seconds=settings.SEAT_HOLD_SECONDS)
            mine.exclude(label__in=seats).delete()
            already = set(mine.values_list("label", flat=True))
            SeatHold.objects.bulk_create(
                SeatHold(show=show, user=user, label=label, expires_at=expires_at)
                for label in seats
                if label not in already
            )
    except IntegrityError:
        raise BookingError("One of those seats was just taken. Please choose again.")
    return expires_at


def release_seats(user, show):
    with transaction.atomic():
        cancel_waiting_payments(user, show, reason="Seats released by the user.")
        lock_show(show)
        SeatHold.objects.filter(show=show, user=user).delete()


def current_hold(user, show):
    """(seat labels, seconds left) for this user's unexpired hold."""
    now = timezone.now()
    holds = list(SeatHold.objects.filter(show=show, user=user, expires_at__gt=now))
    if not holds:
        return [], 0
    seconds = (min(h.expires_at for h in holds) - now).total_seconds()
    return [h.label for h in holds], max(1, round(seconds))


def seat_states(user, show):
    """What the seat map shows right now. Never says who holds a seat."""
    mine, seconds_left = current_hold(user, show)
    booked = sorted(show.booked_seats.values_list("label", flat=True))
    reserved = sorted(
        show.holds.filter(expires_at__gt=timezone.now()).exclude(user=user).values_list("label", flat=True)
    )
    return {
        "booked": booked,
        "reserved": reserved,
        "mine": mine,
        "seconds_left": seconds_left,
        "available": len(VALID_SEATS) - len(booked) - len(reserved) - len(mine),
    }
