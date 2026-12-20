from datetime import timedelta

from django.db import migrations, models
from django.utils import timezone


def remove_overlapping_future_shows(apps, schema_editor):
    """Older generated data put two movies on one screen at the same time.

    Only FUTURE shows that nobody has booked, held or paid for are removed. Shows that have
    bookings are always kept, so no ticket is ever changed.
    """
    Show = apps.get_model("movies", "Show")
    now = timezone.now()
    keep_end = {}  # screen id -> end of the last kept show
    for show in Show.objects.select_related("movie").order_by("screen_id", "start_time", "pk"):
        length = timedelta(minutes=(show.movie.duration_minutes or 180) + 15)
        previous_end = keep_end.get(show.screen_id)
        overlaps = previous_end is not None and show.start_time < previous_end
        removable = (
            show.start_time > now
            and not show.bookings.exists()
            and not show.holds.exists()
            and not show.payments.exists()
        )
        if overlaps and removable:
            show.delete()
            continue
        if previous_end is None or show.start_time + length > previous_end:
            keep_end[show.screen_id] = show.start_time + length


class Migration(migrations.Migration):

    dependencies = [("movies", "0014_payment_attempts")]

    operations = [
        migrations.AddField(
            model_name="payment", name="expires_at", field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="payment", name="refund_id",
            field=models.CharField(blank=True, max_length=255, null=True, unique=True, verbose_name="refund ID"),
        ),
        migrations.AddField(
            model_name="payment", name="refunded_at", field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="booking", name="checked_in_at", field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(remove_overlapping_future_shows, migrations.RunPython.noop),
    ]
