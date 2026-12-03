"""Give bookings made before Task 2 a booking ID and verification token."""
import secrets

from django.db import migrations


def fill(apps, schema_editor):
    Booking = apps.get_model("movies", "Booking")
    for booking in Booking.objects.filter(reference__isnull=True).iterator():
        booking.reference = "BK" + secrets.token_hex(5).upper()
        booking.verification_token = secrets.token_urlsafe(24)
        booking.save(update_fields=["reference", "verification_token"])


class Migration(migrations.Migration):
    dependencies = [("movies", "0002_ticket_fields")]
    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
