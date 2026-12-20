"""Task 4: pages and the webhook for payments (Razorpay, test mode)."""
import json
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import razorpay_gateway as gateway
from .booking import recover_pending_emails
from .models import Booking, Payment
from .payments import end_payment, seconds_left
from .seats import BookingError, current_hold, hold_seats
from .views import bookable_show

logger = logging.getLogger(__name__)

MAX_AUTO_REFRESHES = 15  # about one minute of waiting for Razorpay, then we stop asking


def own_payment(request, payment_id):
    # Filtering by user means nobody can open or change another person's payment.
    return get_object_or_404(
        Payment.objects.select_related("show__movie", "show__screen"), pk=payment_id, user=request.user
    )


@never_cache
@login_required
def payment_pay(request, payment_id):
    """The page that opens Razorpay's payment window for a saved Payment."""
    payment = own_payment(request, payment_id)
    if payment.status != Payment.Status.CREATED or not payment.order_id:
        messages.error(request, "This payment is not waiting for money any more.")
        return redirect("profile")
    held, _ = current_hold(request.user, payment.show)
    if seconds_left(payment) <= 0 or not set(payment.seats) <= set(held):
        # The 2-minute hold is over (it is not extended while paying), so the seats were released.
        end_payment(payment.pk, Payment.Status.EXPIRED, "The 2-minute seat hold ended before the payment was made.")
        messages.error(request, "Your 2-minute seat hold ended, so the seats were released. Please choose them again.")
        return redirect("book_show", show_id=payment.show_id)
    return render(request, "movies/pay.html", {
        "payment": payment, "checkout": gateway.checkout_options(payment), "seconds_left": seconds_left(payment),
    })


@require_POST
@login_required
def payment_verify(request, payment_id):
    """The browser sends the three values Razorpay gave it after the customer paid.

    The browser is not trusted. The booking is made only if the signature is right (proving
    Razorpay produced it) AND Razorpay itself confirms the payment when our server asks.
    """
    payment = own_payment(request, payment_id)
    order_id = request.POST.get("razorpay_order_id", "")
    razorpay_payment_id = request.POST.get("razorpay_payment_id", "")
    signature = request.POST.get("razorpay_signature", "")
    try:
        valid = order_id == payment.order_id and gateway.verify_checkout_signature(
            order_id, razorpay_payment_id, signature
        )
    except gateway.PaymentConfigError:
        valid = False
    if not valid:
        logger.warning("Payment %s: checkout signature check failed", payment.pk)
        messages.error(request, "We could not verify that payment, so nothing was booked.")
        return redirect("profile")

    if payment.status != Payment.Status.PAID:
        try:
            gateway.settle_payment(payment, razorpay_payment_id)
        except (gateway.PaymentConfigError, gateway.GatewayError):
            pass  # the status page and the webhook will settle it
    return redirect("payment_success", payment_id=payment.pk)


@require_POST
@login_required
def payment_failed(request, payment_id):
    """The payment window told the browser that an attempt failed (or was closed).

    The browser is not trusted to say a payment SUCCEEDED, and it is never believed about that.
    Our server first asks Razorpay what happened (paid? failed?). If Razorpay shows no paid
    payment and the window reported a failure reason, the payment is closed as failed and the
    seats are released. The worst a user can do with a false report is free their own seats,
    which the Cancel button does anyway. A payment that is really paid later is still booked.
    """
    payment = own_payment(request, payment_id)
    reason = request.POST.get("reason", "").strip()[:200]
    reported_id = request.POST.get("payment_id", "").strip()  # the pay_... ID of the failed attempt, if Razorpay gave one
    if payment.status == Payment.Status.CREATED:
        try:
            gateway.record_reported_attempt(payment, reported_id, reason)
            payment = gateway.sync_payment(payment)
        except (gateway.PaymentConfigError, gateway.GatewayError):
            return JsonResponse({"status": payment.status})  # cannot check, so change nothing
        if payment.status == Payment.Status.CREATED and reason:
            payment = end_payment(payment.pk, Payment.Status.FAILED, reason)
    return JsonResponse({"status": payment.status})


@never_cache
@login_required
def payment_success(request, payment_id):
    """Shows what happened to a payment. Arriving here proves nothing by itself."""
    payment = own_payment(request, payment_id)
    if payment.status == Payment.Status.CREATED:
        try:
            payment = gateway.sync_payment(payment)
        except (gateway.PaymentConfigError, gateway.GatewayError):
            pass  # the webhook will still settle it

    if payment.status == Payment.Status.PAID:
        messages.success(
            request,
            f"Payment received. Booking {payment.booking.reference} is confirmed and your ticket "
            f"will be emailed to {payment.booking.email}.",
        )
        return redirect("profile")
    if payment.status != Payment.Status.CREATED:
        messages.error(request, payment.failure_reason or f"This payment is {payment.get_status_display().lower()}.")
        return redirect("profile")

    tries = int(request.GET["tries"]) if request.GET.get("tries", "").isdigit() else 0
    return render(request, "movies/payment_waiting.html", {
        "payment": payment, "tries": tries + 1, "keep_refreshing": tries < MAX_AUTO_REFRESHES,
    })


@require_POST
@login_required
def payment_cancel(request, payment_id):
    """The customer chose to cancel. The seats are released at once."""
    payment = own_payment(request, payment_id)
    if payment.status == Payment.Status.CREATED:
        end_payment(payment.pk, Payment.Status.CANCELLED, "Cancelled by you.")
        messages.success(request, "Payment cancelled. Your seats were released. You can retry below.")
    return redirect("profile")


@require_POST
@login_required
def payment_retry(request, payment_id):
    """Hold the same seats again (if they are still free) and go back to checkout."""
    payment = own_payment(request, payment_id)
    retryable = (Payment.Status.FAILED, Payment.Status.CANCELLED, Payment.Status.EXPIRED)
    if payment.status not in retryable:
        messages.error(request, "Only a failed, cancelled or expired payment can be retried.")
        return redirect("profile")
    try:
        show = bookable_show(payment.show_id)
        hold_seats(request.user, show, payment.seats)
    except Http404:
        messages.error(request, "This show has already started or is no longer on sale.")
        return redirect("profile")
    except BookingError as error:
        messages.error(request, f"{error} Please choose seats again.")
        return redirect("profile")
    return redirect("checkout", show_id=show.pk)


@csrf_exempt  # Razorpay's server cannot send our CSRF cookie. The signature check replaces it.
@require_POST
def payment_webhook(request):
    if not settings.RAZORPAY_WEBHOOK_SECRET:
        return HttpResponse("Webhook secret is not set.", status=503)
    payload = request.body  # the RAW bytes: the signature is calculated over exactly these
    if not gateway.webhook_signature_is_valid(payload, request.META.get("HTTP_X_RAZORPAY_SIGNATURE", "")):
        return HttpResponse("Invalid signature.", status=400)
    try:
        event = json.loads(payload)
    except ValueError:
        return HttpResponse("Invalid body.", status=400)

    try:
        gateway.handle_event(event)
    except Exception:
        # A 500 tells Razorpay to send the event again later. Nothing is lost.
        logger.exception("Webhook failed")
        return HttpResponse("Could not process the event.", status=500)
    return HttpResponse("ok")


@never_cache
@login_required
def profile(request):
    """Payment history and booking history of the signed-in user."""
    gateway.refresh_waiting_payments(request.user)
    recover_pending_emails()
    payments = (
        Payment.objects.filter(user=request.user)
        .select_related("show__movie", "show__screen", "booking")
        .prefetch_related("attempts")
    )
    bookings = (
        Booking.objects.filter(user=request.user)
        .select_related("show__movie", "show__screen__theater__city")
        .prefetch_related("seats")
        .order_by("-created_at", "-pk")
    )
    context = {
        "payments": Paginator(payments, 10).get_page(request.GET.get("ppage")),
        "bookings": Paginator(bookings, 10).get_page(request.GET.get("bpage")),
        "retryable": (Payment.Status.FAILED, Payment.Status.CANCELLED, Payment.Status.EXPIRED),
    }
    return render(request, "movies/profile.html", context)
