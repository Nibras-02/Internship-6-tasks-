"""Background tasks run by the Celery worker."""
from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import Booking
from .tickets import build_ticket_pdf, cancellation_note


@shared_task(bind=True, max_retries=5, acks_late=True)
def send_ticket_email(self, booking_id):
    error = None
    # The booking row is locked while the email is sent. If the same task runs twice at once
    # (for example the recovery job and the original), the second one waits here, then sees
    # "sent" and stops, so a customer never gets the same ticket twice.
    with transaction.atomic():
        booking = (
            Booking.objects.select_for_update(of=("self",))
            .filter(pk=booking_id, status=Booking.Status.CONFIRMED)
            .select_related("user", "show__movie__language", "show__screen__theater__city")
            .first()
        )
        # Nothing to do if it was cancelled or the email already went out.
        if booking is None or booking.email_status == Booking.EmailStatus.SENT:
            return

        this_booking = Booking.objects.filter(pk=booking_id)
        this_booking.update(email_attempts=F("email_attempts") + 1)
        try:
            message = EmailMessage(
                subject=f"Your ticket for {booking.show.movie.title} ({booking.reference})",
                body=(
                    f"Hi {booking.user.username},\n\n"
                    f"Your booking {booking.reference} is confirmed. The ticket is attached.\n\n"
                    f"{cancellation_note(booking)}\n\n"
                    "Enjoy the movie!"
                ),
                to=[booking.email],
            )
            message.attach(f"ticket-{booking.reference}.pdf", build_ticket_pdf(booking), "application/pdf")
            message.send()
        except Exception as caught:
            error = caught
            this_booking.update(email_error=str(caught)[:300])
        else:
            this_booking.update(
                email_status=Booking.EmailStatus.SENT, email_sent_at=timezone.now(), email_error=""
            )

    if error is None:
        return
    if self.request.retries >= self.max_retries:
        Booking.objects.filter(pk=booking_id).update(email_status=Booking.EmailStatus.FAILED)
        return
    # Wait 30s, 60s, 120s, 240s, 480s between attempts.
    wait = settings.EMAIL_RETRY_BASE_SECONDS * 2 ** self.request.retries
    raise self.retry(exc=error, countdown=wait)


@shared_task
def recover_pending_emails_task():
    """Runs every few minutes (Celery beat) and also when pages are opened: see booking.recover_pending_emails."""
    from .booking import recover_pending_emails

    return recover_pending_emails(force=True)
