from django.db import migrations, models


class Migration(migrations.Migration):
    """Gateway-neutral names for the two IDs of a payment (Razorpay order and payment IDs)."""

    dependencies = [
        ("movies", "0012_payment_email"),
    ]

    operations = [
        migrations.RenameField("payment", "checkout_session_id", "order_id"),
        migrations.RenameField("payment", "payment_intent_id", "transaction_id"),
    ]
