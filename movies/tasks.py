"""Background tasks run by the Celery worker."""
from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMessage
from django.db.models import F
from django.utils import timezone

from .models import Booking
from .tickets import build_ticket_pdf


@shared_task(bind=True, max_retries=5, acks_late=True)
def send_ticket_email(self, booking_id):
    booking = (
        Booking.objects.filter(pk=booking_id, status=Booking.Status.CONFIRMED)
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
                "Enjoy the movie!"
            ),
            to=[booking.email],
        )
        message.attach(f"ticket-{booking.reference}.pdf", build_ticket_pdf(booking), "application/pdf")
        message.send()
    except Exception as error:
        this_booking.update(email_error=str(error)[:300])
        if self.request.retries >= self.max_retries:
            this_booking.update(email_status=Booking.EmailStatus.FAILED)
            return
        # Wait 30s, 60s, 120s, 240s, 480s between attempts.
        wait = settings.EMAIL_RETRY_BASE_SECONDS * 2 ** self.request.retries
        raise self.retry(exc=error, countdown=wait)

    this_booking.update(email_status=Booking.EmailStatus.SENT, email_sent_at=timezone.now(), email_error="")
