"""Task 4: everything that talks to Razorpay (TEST MODE only).

The payment rules (what to do when a payment succeeds, fails or is cancelled) are in
payments.py and need no keys. This file only:
  * creates a Razorpay "order" (the amount to be paid) for a Payment,
  * checks the signature Razorpay's Checkout gives the browser (verify_checkout_signature),
  * checks the signature of Razorpay's webhook calls (webhook_signature_is_valid),
  * asks Razorpay itself what a payment really is before booking (settle_payment),
  * refunds a payment in the rare case the seats were lost.

The Key ID is public (the browser needs it). The Key Secret and the webhook secret are used
ONLY here, on the server. The browser never sees them.
"""
import hashlib
import hmac
import logging
import re
from datetime import timedelta
from decimal import Decimal

import razorpay
import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import Payment
from .payments import confirm_payment, end_payment, payment_deadline, record_attempt, seconds_left

logger = logging.getLogger(__name__)

TIMEOUT = 15  # seconds to wait for Razorpay before giving up
# Every way a call to Razorpay can fail (network down, Razorpay error, bad request).
API_ERRORS = (
    razorpay.errors.BadRequestError,
    razorpay.errors.GatewayError,
    razorpay.errors.ServerError,
    requests.exceptions.RequestException,
)


class PaymentConfigError(Exception):
    """Razorpay is not set up (or set up with a live key). The message is safe to show."""


class GatewayError(Exception):
    """Razorpay could not be reached or refused the request. The message is safe to show."""


def api():
    """A Razorpay client that uses the keys from the settings."""
    key_id, key_secret = settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET
    if not key_id or not key_secret:
        raise PaymentConfigError("Online payment is not set up yet (no Razorpay test keys).")
    if not key_id.startswith("rzp_test_"):
        # This project is for learning. A live key could take real money, so it is refused.
        raise PaymentConfigError("Only Razorpay TEST keys are allowed in this project.")
    return razorpay.Client(auth=(key_id, key_secret))


def to_minor_units(amount):
    """Razorpay wants paise: 150.00 rupees is 15000."""
    return int((Decimal(amount) * 100).quantize(Decimal("1")))


def create_order(payment):
    """Ask Razorpay for an order for this Payment and save its ID. Returns the order ID.

    A Payment gets only one order. start_payment hands the same pending Payment to two quick
    clicks, so the row is locked here: the first request creates the order, the others wait for
    the lock, then find the order ID already saved and reuse it.
    """
    with transaction.atomic():
        locked = Payment.objects.select_for_update().get(pk=payment.pk)
        if locked.order_id:
            payment.order_id = locked.order_id
            return locked.order_id
        client = api()
        try:
            order = client.order.create(
                {
                    "amount": to_minor_units(payment.amount),
                    "currency": payment.currency.upper(),
                    "receipt": f"payment-{payment.pk}",  # our own reference, up to 40 characters
                    "notes": {"payment_id": str(payment.pk)},
                },
                timeout=TIMEOUT,
            )
        except API_ERRORS as error:
            logger.exception("Razorpay refused to create an order for payment %s", payment.pk)
            raise GatewayError("Razorpay could not start the payment. Please try again.") from error
        Payment.objects.filter(pk=payment.pk).update(order_id=order["id"])
    payment.order_id = order["id"]
    return order["id"]


def checkout_options(payment):
    """What the browser needs to open Razorpay's payment window. Contains no secret."""
    show = payment.show
    return {
        "key": settings.RAZORPAY_KEY_ID,
        "order_id": payment.order_id,
        "amount": to_minor_units(payment.amount),
        "currency": payment.currency.upper(),
        "name": settings.SITE_NAME,
        "description": f"{show.movie.title}: seats {', '.join(payment.seats)}",
        "prefill": {"email": payment.email},
        "timeout": max(1, seconds_left(payment)),  # the window closes when the 2-minute seat hold ends
        "theme": {"color": "#4a2f85"},
    }


def verify_checkout_signature(order_id, payment_id, signature):
    """Check the signature Razorpay's Checkout hands to the browser after a successful payment.

    Razorpay signs "<order_id>|<payment_id>" with HMAC-SHA256 using our Key Secret. Only
    Razorpay and our server know the secret, so a made-up signature cannot pass.
    """
    client = api()
    try:
        client.utility.verify_payment_signature(
            {"razorpay_order_id": order_id, "razorpay_payment_id": payment_id, "razorpay_signature": signature}
        )
    except razorpay.errors.SignatureVerificationError:
        return False
    return True


def webhook_signature_is_valid(raw_body, signature):
    """Check a webhook call: HMAC-SHA256 of the RAW body, keyed with our webhook secret."""
    secret = settings.RAZORPAY_WEBHOOK_SECRET
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)  # constant time: leaks nothing about the answer


def settle_payment(payment, razorpay_payment_id):
    """Ask Razorpay what this payment really is. If it is paid and correct, book the seats.

    Used after a verified checkout signature AND after a verified webhook, so a booking never
    depends on something the browser or a webhook merely claims.
    """
    client = api()
    try:
        data = client.payment.fetch(razorpay_payment_id, timeout=TIMEOUT)
        if data.get("status") == "authorized":
            # Not captured yet (Razorpay's auto-capture is off). Capturing takes the money.
            try:
                data = client.payment.capture(
                    razorpay_payment_id, to_minor_units(payment.amount), {"currency": payment.currency.upper()},
                    timeout=TIMEOUT,
                )
            except razorpay.errors.BadRequestError:
                data = client.payment.fetch(razorpay_payment_id, timeout=TIMEOUT)  # captured meanwhile
    except API_ERRORS as error:
        logger.exception("Could not check Razorpay payment %s", razorpay_payment_id)
        raise GatewayError("Could not reach Razorpay.") from error

    if data.get("order_id") != payment.order_id:
        logger.error("Payment %s: Razorpay payment %s belongs to another order", payment.pk, razorpay_payment_id)
        return payment
    record_attempt(payment, razorpay_payment_id, data.get("status") or "unknown", data.get("error_description") or "")
    if data.get("status") != "captured":
        return payment
    if data.get("amount") != to_minor_units(payment.amount) or (data.get("currency") or "").lower() != payment.currency:
        # Never book for an amount we did not ask for. A person must look at this one.
        logger.error("Payment %s: Razorpay says %s %s, we asked for %s", payment.pk, data.get("amount"),
                     data.get("currency"), payment.amount)
        Payment.objects.filter(pk=payment.pk).update(failure_reason="Paid amount does not match. Check in Razorpay.")
        return payment
    return confirm_payment(payment.pk, razorpay_payment_id, refund=refund_payment)


def refund_payment(payment, reason="Seats were no longer available"):
    """Give the money back through Razorpay (test mode). Returns Razorpay's refund ID (rfnd_...).

    Used when seats were lost after paying, and when an admin cancels a booking.
    If a refund for the full amount already exists (a retry after a lost answer), its ID is returned.
    """
    client = api()
    try:
        refund = client.payment.refund(
            payment.transaction_id,
            {
                "amount": to_minor_units(payment.amount),
                "notes": {"reason": reason[:200], "payment_id": str(payment.pk)},
            },
            timeout=TIMEOUT,
        )
        return refund.get("id")
    except razorpay.errors.BadRequestError as error:
        if "refund" in str(error).lower() and "fully" in str(error).lower():
            try:
                for item in client.payment.fetch_multiple_refund(payment.transaction_id, {}, timeout=TIMEOUT).get("items", []):
                    if item.get("id"):
                        return item["id"]
            except API_ERRORS:
                pass
        logger.exception("Refund failed for payment %s", payment.pk)
        raise GatewayError("Razorpay refused the refund.") from error
    except API_ERRORS as error:
        logger.exception("Refund failed for payment %s", payment.pk)
        raise GatewayError("The refund failed.") from error


PAY_ID = re.compile(r"pay_[A-Za-z0-9]{6,40}")


def record_reported_attempt(payment, razorpay_payment_id, reason):
    """Save the transaction ID the browser reported for a failed attempt, after Razorpay confirms it.

    Razorpay's window gives the browser the failed attempt's pay_... ID. The browser is not trusted:
    we fetch that payment from Razorpay and keep it only if it belongs to THIS order. A payment that
    turns out to be paid is booked, never recorded as a failure.
    """
    if not razorpay_payment_id or not PAY_ID.fullmatch(razorpay_payment_id) or not payment.order_id:
        return
    client = api()
    try:
        data = client.payment.fetch(razorpay_payment_id, timeout=TIMEOUT)
    except API_ERRORS:
        logger.warning("Could not check the reported attempt %s", razorpay_payment_id)
        return
    if data.get("order_id") != payment.order_id:
        return
    if data.get("status") in ("authorized", "captured"):
        settle_payment(payment, razorpay_payment_id)
        return
    record_attempt(payment, razorpay_payment_id, "failed", data.get("error_description") or reason)


def sync_payment(payment):
    """Ask Razorpay what happened to this order (server-to-server, using our secret key).

    Paid -> book the seats. Only failed attempts -> close the payment as failed and release the seats.
    This does the same job as the webhook, so payments are settled even when no webhook arrives.
    """
    if not payment.order_id:
        return payment
    client = api()
    try:
        items = client.order.payments(payment.order_id, timeout=TIMEOUT).get("items", [])
    except API_ERRORS as error:
        logger.exception("Could not read the payments of order %s", payment.order_id)
        raise GatewayError("Could not reach Razorpay.") from error
    for item in items:
        if item.get("status") in ("authorized", "captured"):
            settle_payment(payment, item["id"])
            break
    else:
        # Keep the ID of every attempt Razorpay knows about, even one still shown as "created".
        for item in items:
            record_attempt(payment, item.get("id"), item.get("status") or "unknown", item.get("error_description") or "")
        failed = [item for item in items if item.get("status") == "failed"]
        if failed:  # attempts were made and none succeeded
            reason = failed[-1].get("error_description") or "The payment failed."
            end_payment(payment.pk, Payment.Status.FAILED, reason)
    payment.refresh_from_db()
    return payment


def refresh_waiting_payments(user):
    """Ask Razorpay about this user's payments that are still "waiting", and update them.

    Paid -> booked. Only failed attempts -> failed, seats freed. Still nothing long after
    nobody can be paying any more -> expired, seats freed. This covers a missed webhook, a
    failure the browser did not report, and people who simply closed the tab.
    """
    # A minute of grace after the hold ends, so a payment finished in the last second is still found.
    cutoff = timezone.now() - timedelta(seconds=60)
    for payment in Payment.objects.filter(user=user, status=Payment.Status.CREATED)[:5]:
        try:
            payment = sync_payment(payment)
        except PaymentConfigError:
            pass
        except GatewayError:
            continue  # cannot be sure: try again next time the page is opened
        if payment.status == Payment.Status.CREATED and payment_deadline(payment) < cutoff:
            end_payment(payment.pk, Payment.Status.EXPIRED, "The payment window ended without a payment.")


def refresh_all_waiting_payments(limit=200):
    """The same check for every user (used by `manage.py reconcile_payments`). Returns how many were looked at."""
    checked = 0
    cutoff = timezone.now() - timedelta(seconds=60)
    for payment in Payment.objects.filter(status=Payment.Status.CREATED).order_by("created_at")[:limit]:
        checked += 1
        try:
            payment = sync_payment(payment)
        except PaymentConfigError:
            break
        except GatewayError:
            continue
        if payment.status == Payment.Status.CREATED and payment_deadline(payment) < cutoff:
            end_payment(payment.pk, Payment.Status.EXPIRED, "The payment window ended without a payment.")
    return checked


def handle_event(event):
    """Act on one webhook event. The signature was already checked by the view.

    Safe to run more than once for the same event: every rule in payments.py ignores repeats.
    Returns a short text (used only in tests and logs).
    """
    kind = event.get("event", "")
    entity = (((event.get("payload") or {}).get("payment") or {}).get("entity")) or {}
    order_id = entity.get("order_id")
    if kind not in ("payment.authorized", "payment.captured", "order.paid", "payment.failed"):
        return "ignored"
    payment = Payment.objects.filter(order_id=order_id).first() if order_id else None
    if payment is None:
        logger.warning("Webhook %s: no payment found for order %s", kind, order_id)
        return "unknown payment"

    if kind == "payment.failed":
        # A failed attempt releases the seats at once. If the customer tries again in the same
        # window and succeeds, confirm_payment books the seats if they are still free, or refunds.
        record_attempt(payment, entity.get("id"), "failed", entity.get("error_description") or "")
        end_payment(payment.pk, Payment.Status.FAILED, entity.get("error_description") or "The payment failed.")
        return "failed"

    settle_payment(payment, entity.get("id"))
    return "settled"
