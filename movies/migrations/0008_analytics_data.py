"""Fill amounts for older bookings and index users by joining date."""
from django.db import migrations


def fill_money(apps, schema_editor):
    Booking = apps.get_model("movies", "Booking")
    for booking in Booking.objects.select_related("show").iterator():
        booking.amount = booking.show.price * booking.seat_count
        if booking.status == "cancelled":
            # The real time was not recorded; use the booking time.
            booking.cancelled_at = booking.created_at
            booking.refund_amount = booking.amount
        booking.save(update_fields=["amount", "cancelled_at", "refund_amount"])


class Migration(migrations.Migration):
    dependencies = [("movies", "0007_analytics"), ("auth", "0012_alter_user_first_name_max_length")]

    operations = [
        migrations.RunPython(fill_money, migrations.RunPython.noop),
        # auth_user belongs to Django, so the index is added with SQL.
        migrations.RunSQL(
            "CREATE INDEX IF NOT EXISTS auth_user_date_joined_idx ON auth_user (date_joined)",
            "DROP INDEX IF EXISTS auth_user_date_joined_idx",
        ),
    ]
