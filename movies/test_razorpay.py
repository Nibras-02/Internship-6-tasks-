"""Task 4 tests: the whole payment flow with a FAKE Razorpay.

Razorpay's servers are never contacted. The real Razorpay Python library runs, but the one
function that sends HTTP requests is replaced by FakeRazorpay, which answers like Razorpay
and remembers what it was asked. Signatures are made with made-up secrets using the same
HMAC-SHA256 rules Razorpay uses, so our real signature checks are what is tested.
What only real test keys can check is listed in README_TASK4.md.
"""
import hashlib
import hmac
import json
from datetime import timedelta
from unittest import mock

import razorpay
import requests
from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Booking, Payment, SeatHold
from .razorpay_gateway import to_minor_units
from .seats import hold_seats
from .test_seats import expire, make_show

KEY_SECRET = "unit_test_key_secret"
WEBHOOK_SECRET = "unit_test_webhook_secret"
CONFIG = dict(
    RAZORPAY_KEY_ID="rzp_test_unit", RAZORPAY_KEY_SECRET=KEY_SECRET, RAZORPAY_WEBHOOK_SECRET=WEBHOOK_SECRET
)


def sign(message, secret):
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


class FakeRazorpay:
    """Answers the few Razorpay API calls our code makes, and records them."""

    def __init__(self):
        self.orders, self.payments, self.calls = {}, {}, []
        self.fail_with = None  # set to an exception to make every call fail

    def add_payment(self, order_id, status="captured", amount=None, pay_id="pay_test_1", currency="INR"):
        if amount is None:
            amount = self.orders[order_id]["amount"]
        data = {"id": pay_id, "entity": "payment", "order_id": order_id, "status": status,
                "amount": amount, "currency": currency, "error_description": None}
        self.payments[pay_id] = data
        return data

    def request(self, method, path, **options):
        self.calls.append((method, path, json.loads(options["data"]) if options.get("data") else {}))
        if self.fail_with:
            raise self.fail_with
        body = self.calls[-1][2]
        parts = path.strip("/").split("/")[1:]  # drop "v1"
        if (method, parts) == ("post", ["orders"]):
            order_id = f"order_test_{len(self.orders) + 1}"
            self.orders[order_id] = dict(body, id=order_id, status="created")
            return self.orders[order_id]
        if method == "get" and parts[0] == "orders" and parts[-1] == "payments":
            return {"items": [p for p in self.payments.values() if p["order_id"] == parts[1]]}
        if method == "get" and parts[0] == "payments":
            return self.payments[parts[1]]
        if (method, parts[0], parts[-1]) == ("post", "payments", "capture"):
            self.payments[parts[1]]["status"] = "captured"
            return self.payments[parts[1]]
        if (method, parts[0], parts[-1]) == ("post", "payments", "refund"):
            return {"id": "rfnd_test_1", "payment_id": parts[1], "amount": body["amount"]}
        raise AssertionError(f"unexpected Razorpay call {method} {path}")

    def refunds(self):
        return [call for call in self.calls if call[1].endswith("/refund")]


@override_settings(SITE_URL="http://testserver", **CONFIG)
class RazorpayFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.show = make_show()
        cls.asha = User.objects.create_user("asha", email="asha@example.com")
        cls.ben = User.objects.create_user("ben", email="ben@example.com")

    def setUp(self):
        self.fake = FakeRazorpay()
        patcher = mock.patch.object(
            razorpay.Client, "request", new=lambda client, method, path, **o: self.fake.request(method, path, **o)
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_login(self.asha)
        self.book_url = reverse("book_show", args=[self.show.pk])
        self.checkout_url = reverse("checkout", args=[self.show.pk])

    # helpers
    def pay(self, seats=("A1", "A2"), client=None):
        """Choose seats and click Pay. Returns the saved Payment (with its Razorpay order)."""
        client = client or self.client
        client.post(self.book_url, {"seats": list(seats)})
        self.last_response = client.post(self.checkout_url, {"email": "asha@example.com"})
        return Payment.objects.latest("pk")

    def customer_pays(self, payment, status="captured", pay_id="pay_test_1", amount=None):
        return self.fake.add_payment(payment.order_id, status=status, pay_id=pay_id, amount=amount)

    def verify(self, payment, pay_id="pay_test_1", client=None, signature=None, order_id=None):
        order_id = order_id or payment.order_id
        signature = signature if signature is not None else sign(f"{order_id}|{pay_id}", KEY_SECRET)
        return (client or self.client).post(reverse("payment_verify", args=[payment.pk]), {
            "razorpay_order_id": order_id, "razorpay_payment_id": pay_id, "razorpay_signature": signature,
        })

    def webhook(self, event, pay, secret=WEBHOOK_SECRET, client=None):
        body = json.dumps({"entity": "event", "event": event, "payload": {"payment": {"entity": pay}}})
        return (client or Client()).post(
            reverse("payment_webhook"), body, content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE=sign(body, secret),
        )

    def held(self, user):
        return set(SeatHold.objects.filter(user=user).values_list("label", flat=True))

    # 1. paying never books by itself
    def test_pay_click_saves_payment_creates_order_and_shows_payment_window_without_booking(self):
        payment = self.pay()
        self.assertRedirects(self.last_response, reverse("payment_pay", args=[payment.pk]))
        self.assertEqual(payment.status, Payment.Status.CREATED)
        self.assertEqual(payment.order_id, "order_test_1")
        self.assertFalse(Booking.objects.exists())
        method, path, body = self.fake.calls[0]
        self.assertEqual((method, path), ("post", "/v1/orders"))
        self.assertEqual((body["amount"], body["currency"]), (150 * 2 * 100, "INR"))
        self.assertEqual(body["notes"], {"payment_id": str(payment.pk)})
        self.assertEqual(self.held(self.asha), {"A1", "A2"})  # seats stay held while paying

        page = self.client.get(reverse("payment_pay", args=[payment.pk]))
        self.assertContains(page, "order_test_1")
        self.assertContains(page, "rzp_test_unit")  # the public Key ID is meant for the browser
        self.assertNotContains(page, KEY_SECRET)  # the secrets never reach the browser
        self.assertNotContains(page, WEBHOOK_SECRET)
        self.assertContains(page, "checkout.razorpay.com")

    def test_pay_page_is_only_for_waiting_payments_of_the_owner(self):
        payment = self.pay()
        other = Client()
        other.force_login(self.ben)
        self.assertEqual(other.get(reverse("payment_pay", args=[payment.pk])).status_code, 404)
        self.client.post(reverse("payment_cancel", args=[payment.pk]))
        response = self.client.get(reverse("payment_pay", args=[payment.pk]), follow=True)
        self.assertContains(response, "not waiting for money")

    # 2. successful payment: checkout signature + Razorpay's own answer
    def test_verified_payment_creates_one_booking_with_transaction_id(self):
        payment = self.pay()
        self.customer_pays(payment)
        response = self.verify(payment)
        self.assertRedirects(response, reverse("payment_success", args=[payment.pk]), fetch_redirect_response=False)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertEqual(payment.transaction_id, "pay_test_1")
        self.assertEqual(payment.booking.payment_reference, "pay_test_1")
        self.assertEqual(Booking.objects.count(), 1)
        self.assertEqual(self.held(self.asha), set())
        page = self.client.get(reverse("payment_success", args=[payment.pk]), follow=True)
        self.assertContains(page, "Payment received")
        self.verify(payment)  # pressing refresh and sending it again
        self.assertEqual(Booking.objects.count(), 1)

    def test_wrong_signature_wrong_order_or_other_user_books_nothing(self):
        payment = self.pay()
        self.customer_pays(payment)
        self.verify(payment, signature="0" * 64)
        self.verify(payment, signature=sign("order_other|pay_test_1", KEY_SECRET), order_id="order_other")
        self.verify(payment, signature=sign(f"{payment.order_id}|pay_test_1", "wrong_secret"))
        other = Client()
        other.force_login(self.ben)
        self.assertEqual(self.verify(payment, client=other).status_code, 404)
        self.assertEqual(self.client.get(reverse("payment_verify", args=[payment.pk])).status_code, 405)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CREATED)
        self.assertFalse(Booking.objects.exists())

    def test_good_signature_is_not_enough_if_razorpay_does_not_say_captured(self):
        payment = self.pay()
        self.customer_pays(payment, status="failed")
        self.verify(payment)
        self.assertFalse(Booking.objects.exists())

    def test_authorized_payment_is_captured_before_booking(self):
        payment = self.pay()
        self.customer_pays(payment, status="authorized")
        self.verify(payment)
        self.assertEqual(Booking.objects.count(), 1)
        capture = [c for c in self.fake.calls if c[1].endswith("/capture")]
        self.assertEqual(capture[0][2], {"currency": "INR", "amount": 30000})

    def test_payment_of_another_order_or_wrong_amount_is_never_booked(self):
        payment = self.pay()
        self.fake.payments["pay_x"] = {"id": "pay_x", "order_id": "order_somebody_else", "status": "captured",
                                        "amount": 30000, "currency": "INR"}
        self.verify(payment, pay_id="pay_x")
        self.assertFalse(Booking.objects.exists())
        self.customer_pays(payment, amount=100)  # paid only 1 rupee
        self.verify(payment)
        self.assertFalse(Booking.objects.exists())
        payment.refresh_from_db()
        self.assertIn("does not match", payment.failure_reason)

    def test_success_page_waits_politely_when_nothing_is_paid_yet(self):
        payment = self.pay()
        page = self.client.get(reverse("payment_success", args=[payment.pk]))
        self.assertContains(page, "Checking your payment")
        self.fake.fail_with = requests.exceptions.ConnectionError("down")
        page = self.client.get(reverse("payment_success", args=[payment.pk]))
        self.assertContains(page, "Checking your payment")  # Razorpay unreachable: no crash
        self.assertFalse(Booking.objects.exists())

    # 3. webhook verification
    def test_signed_webhook_creates_booking_and_duplicates_never_make_a_second(self):
        payment = self.pay()
        pay = self.customer_pays(payment)
        for event in ("payment.captured", "payment.captured", "order.paid", "payment.authorized"):
            self.assertEqual(self.webhook(event, pay).status_code, 200)
        self.assertEqual(Booking.objects.count(), 1)
        self.assertEqual(Payment.objects.get().status, Payment.Status.PAID)

    def test_browser_return_and_webhook_together_still_make_one_booking(self):
        payment = self.pay()
        pay = self.customer_pays(payment)
        self.verify(payment)
        self.webhook("payment.captured", pay)
        self.assertEqual(Booking.objects.count(), 1)

    def test_wrong_secret_missing_header_and_changed_body_are_rejected(self):
        payment = self.pay()
        pay = self.customer_pays(payment)
        self.assertEqual(self.webhook("payment.captured", pay, secret="wrong").status_code, 400)
        body = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": pay}}})
        url = reverse("payment_webhook")
        self.assertEqual(Client().post(url, body, content_type="application/json").status_code, 400)
        signature = sign(body, WEBHOOK_SECRET)
        tampered = body.replace("pay_test_1", "pay_test_2")
        response = Client().post(url, tampered, content_type="application/json", HTTP_X_RAZORPAY_SIGNATURE=signature)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)
        self.assertFalse(Booking.objects.exists())

    def test_webhook_needs_no_csrf_token_but_only_accepts_post(self):
        payment = self.pay()
        pay = self.customer_pays(payment)
        strict = Client(enforce_csrf_checks=True)
        self.assertEqual(self.webhook("payment.captured", pay, client=strict).status_code, 200)
        self.assertEqual(Client().get(reverse("payment_webhook")).status_code, 405)

    @override_settings(RAZORPAY_WEBHOOK_SECRET="")
    def test_webhook_without_a_configured_secret_refuses_everything(self):
        payment = self.pay()
        pay = self.customer_pays(payment)
        self.assertEqual(self.webhook("payment.captured", pay, secret="").status_code, 503)
        self.assertFalse(Booking.objects.exists())

    def test_webhook_for_unknown_orders_and_events_is_ignored_politely(self):
        self.assertEqual(self.webhook("payment.captured", {"id": "pay_1", "order_id": "order_nobody"}).status_code, 200)
        self.assertEqual(self.webhook("refund.created", {"id": "rfnd_1"}).status_code, 200)
        self.assertFalse(Booking.objects.exists())

    # 4. failed, cancelled, retried
    def test_failed_payment_event_closes_the_payment_and_releases_seats(self):
        payment = self.pay()
        pay = dict(self.customer_pays(payment, status="failed"), error_description="Your card was declined.")
        self.webhook("payment.failed", pay)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.FAILED)
        self.assertEqual(payment.failure_reason, "Your card was declined.")
        self.assertEqual(self.held(self.asha), set())
        self.assertFalse(Booking.objects.exists())

    def test_customer_who_retries_in_the_window_after_a_failure_is_still_booked(self):
        payment = self.pay()
        self.webhook("payment.failed", self.customer_pays(payment, status="failed"))
        second = self.customer_pays(payment, pay_id="pay_second")
        self.webhook("payment.captured", second)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertEqual(payment.failure_reason, "")
        self.assertEqual(Booking.objects.count(), 1)

    def test_a_late_failure_event_never_undoes_a_paid_payment(self):
        payment = self.pay()
        paid = self.customer_pays(payment)
        failed = self.customer_pays(payment, status="failed", pay_id="pay_first")
        self.webhook("payment.captured", paid)
        self.webhook("payment.failed", failed)  # arrives out of order, after the success
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertEqual(Booking.objects.count(), 1)

    def test_failed_attempt_reported_by_the_browser_is_checked_with_razorpay_before_closing(self):
        payment = self.pay()
        url = reverse("payment_failed", args=[payment.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        # The browser claims a failure, but Razorpay knows of no failed attempt: nothing changes.
        self.assertEqual(self.client.post(url).json(), {"status": "created"})
        self.assertEqual(self.held(self.asha), {"A1", "A2"})
        self.fake.payments["pay_bad"] = {"id": "pay_bad", "order_id": payment.order_id, "status": "failed",
                                          "amount": 30000, "currency": "INR",
                                          "error_description": "Your card was declined."}
        self.assertEqual(self.client.post(url).json(), {"status": "failed"})
        payment.refresh_from_db()
        self.assertEqual(payment.failure_reason, "Your card was declined.")
        self.assertEqual(self.held(self.asha), set())
        other = Client()
        other.force_login(self.ben)
        self.assertEqual(other.post(url).status_code, 404)

    def test_failure_reported_by_the_window_closes_the_payment_when_razorpay_shows_no_payment(self):
        payment = self.pay()
        url = reverse("payment_failed", args=[payment.pk])
        # Razorpay only has an attempt that never finished ("created"), like a bank page that did not load.
        self.fake.payments["pay_stuck"] = {"id": "pay_stuck", "order_id": payment.order_id, "status": "created",
                                            "amount": 30000, "currency": "INR"}
        self.assertEqual(self.client.post(url).json(), {"status": "created"})  # closing the window alone changes nothing
        response = self.client.post(url, {"reason": "Payment could not be completed."})
        self.assertEqual(response.json(), {"status": "failed"})
        payment.refresh_from_db()
        self.assertEqual(payment.failure_reason, "Payment could not be completed.")
        self.assertEqual(self.held(self.asha), set())

    def test_failure_report_changes_nothing_when_razorpay_cannot_be_asked(self):
        payment = self.pay()
        self.fake.fail_with = requests.exceptions.ConnectionError("down")
        response = self.client.post(reverse("payment_failed", args=[payment.pk]), {"reason": "x"})
        self.assertEqual(response.json(), {"status": "created"})
        self.assertEqual(self.held(self.asha), {"A1", "A2"})

    def test_failed_report_never_closes_a_payment_that_was_paid(self):
        payment = self.pay()
        self.fake.payments["pay_bad"] = {"id": "pay_bad", "order_id": payment.order_id, "status": "failed",
                                          "amount": 30000, "currency": "INR"}
        self.customer_pays(payment, pay_id="pay_good")
        response = self.client.post(reverse("payment_failed", args=[payment.pk]), {"reason": "Declined."})
        self.assertEqual(response.json(), {"status": "paid"})
        self.assertEqual(Booking.objects.count(), 1)

    def test_cancel_releases_seats_and_needs_post(self):
        payment = self.pay()
        self.assertEqual(self.client.get(reverse("payment_cancel", args=[payment.pk])).status_code, 405)
        response = self.client.post(reverse("payment_cancel", args=[payment.pk]))
        self.assertRedirects(response, reverse("profile"))
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CANCELLED)
        self.assertEqual(self.held(self.asha), set())

    def test_payment_that_still_arrives_after_cancel_is_booked_or_refunded_never_lost(self):
        payment = self.pay()
        self.client.post(reverse("payment_cancel", args=[payment.pk]))
        pay = self.customer_pays(payment)  # the customer paid in another tab
        self.webhook("payment.captured", pay)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PAID)  # seats were still free
        self.assertEqual(Booking.objects.count(), 1)

    def test_retry_holds_the_same_seats_again_and_a_new_order_is_made(self):
        payment = self.pay()
        self.client.post(reverse("payment_cancel", args=[payment.pk]))
        response = self.client.post(reverse("payment_retry", args=[payment.pk]))
        self.assertRedirects(response, self.checkout_url)
        self.assertEqual(self.held(self.asha), {"A1", "A2"})
        second = self.pay(seats=("A1", "A2"))
        self.assertNotEqual(second.pk, payment.pk)
        self.assertNotEqual(second.order_id, payment.order_id)
        self.customer_pays(second)
        self.verify(second)
        self.assertEqual(Booking.objects.count(), 1)

    def test_retry_is_refused_when_a_seat_was_taken_meanwhile(self):
        payment = self.pay()
        self.client.post(reverse("payment_cancel", args=[payment.pk]))
        hold_seats(self.ben, self.show, ["A2"])
        response = self.client.post(reverse("payment_retry", args=[payment.pk]), follow=True)
        self.assertContains(response, "choose seats again")
        self.assertEqual(self.held(self.asha), set())

    def test_retry_only_for_failed_cancelled_or_expired(self):
        payment = self.pay()  # still "created"
        response = self.client.post(reverse("payment_retry", args=[payment.pk]), follow=True)
        self.assertContains(response, "Only a failed")
        self.assertEqual(self.client.get(reverse("payment_retry", args=[payment.pk])).status_code, 405)

    def test_pressing_pay_twice_reuses_the_same_payment_and_order(self):
        first = self.pay()
        second = self.pay(seats=("A1", "A2"))
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(len(self.fake.orders), 1)  # one reservation, one Razorpay order
        self.assertEqual(self.held(self.asha), {"A1", "A2"})

    # 5. hold and payment together
    def test_payment_after_hold_expired_still_books_if_seats_are_free(self):
        payment = self.pay()
        pay = self.customer_pays(payment)
        expire(self.asha)
        self.webhook("payment.captured", pay)
        self.assertEqual(Booking.objects.count(), 1)

    def test_paid_but_seat_gone_is_refunded_once_and_not_booked(self):
        payment = self.pay(seats=("A1",))
        pay = self.customer_pays(payment)
        expire(self.asha)
        hold_seats(self.ben, self.show, ["A1"])
        self.webhook("payment.captured", pay)
        self.webhook("payment.captured", pay)  # repeat
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.REFUNDED)
        refunds = self.fake.refunds()
        self.assertEqual(len(refunds), 1)
        self.assertEqual(refunds[0][1], "/v1/payments/pay_test_1/refund")
        self.assertEqual(refunds[0][2]["amount"], 15000)
        self.assertFalse(Booking.objects.exists())

    def test_failed_refund_makes_razorpay_retry_and_books_nothing(self):
        payment = self.pay(seats=("A1",))
        pay = self.customer_pays(payment)
        expire(self.asha)
        hold_seats(self.ben, self.show, ["A1"])
        original = self.fake.request

        def refund_fails(method, path, **options):
            if path.endswith("/refund"):
                raise razorpay.errors.ServerError("down")
            return original(method, path, **options)
        with mock.patch.object(self.fake, "request", side_effect=refund_fails):
            response = self.webhook("payment.captured", pay)
        self.assertEqual(response.status_code, 500)  # Razorpay will send the event again
        self.assertEqual(Payment.objects.get().status, Payment.Status.CREATED)

    # 6. errors on our side of Razorpay
    def test_razorpay_error_at_start_releases_seats_and_marks_payment_failed(self):
        self.client.post(self.book_url, {"seats": ["B1"]})
        self.fake.fail_with = razorpay.errors.ServerError("down")
        response = self.client.post(self.checkout_url, {"email": "asha@example.com"}, follow=True)
        self.assertContains(response, "could not start the payment")
        self.assertEqual(Payment.objects.get().status, Payment.Status.FAILED)
        self.assertEqual(self.held(self.asha), set())

    @override_settings(RAZORPAY_KEY_ID="", RAZORPAY_KEY_SECRET="")
    def test_missing_keys_are_explained_and_seats_released(self):
        self.client.post(self.book_url, {"seats": ["B1"]})
        response = self.client.post(self.checkout_url, {"email": "asha@example.com"}, follow=True)
        self.assertContains(response, "no Razorpay test keys")
        self.assertEqual(self.held(self.asha), set())

    @override_settings(RAZORPAY_KEY_ID="rzp_live_pretend")
    def test_live_keys_are_refused_before_any_call_is_made(self):
        self.client.post(self.book_url, {"seats": ["B1"]})
        response = self.client.post(self.checkout_url, {"email": "asha@example.com"}, follow=True)
        self.assertContains(response, "Only Razorpay TEST keys")
        self.assertEqual(self.fake.calls, [])

    # 7. profile: history of payments and bookings
    def test_profile_lists_own_payments_and_bookings_only(self):
        paid = self.pay(seats=("A1",))
        self.customer_pays(paid)
        self.verify(paid)
        paid.refresh_from_db()
        self.pay(seats=("B1",))
        other = Client()
        other.force_login(self.ben)
        self.pay(seats=("C1",), client=other)
        page = self.client.get(reverse("profile"))
        self.assertContains(page, "pay_test_1")
        self.assertContains(page, "Paid")
        self.assertContains(page, "Waiting for payment")
        self.assertContains(page, paid.booking.reference)
        self.assertContains(page, "order_test_2")
        self.assertNotContains(page, "order_test_3")  # Ben's payment
        self.assertContains(self.client.get(reverse("booking_history")), "pay_test_1")
        self.client.logout()
        self.assertEqual(self.client.get(reverse("profile")).status_code, 302)  # login needed

    def test_nobody_can_use_another_persons_payment(self):
        payment = self.pay()
        other = Client()
        other.force_login(self.ben)
        self.assertEqual(other.get(reverse("payment_success", args=[payment.pk])).status_code, 404)
        self.assertEqual(other.post(reverse("payment_cancel", args=[payment.pk])).status_code, 404)
        self.assertEqual(other.post(reverse("payment_retry", args=[payment.pk])).status_code, 404)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CREATED)

    # 8. abandoned payments
    def age(self, payment, minutes=60):
        """Pretend the payment's 2-minute hold ended `minutes` minutes ago."""
        Payment.objects.filter(pk=payment.pk).update(expires_at=timezone.now() - timedelta(minutes=minutes))

    def test_abandoned_payment_is_closed_when_the_profile_opens(self):
        payment = self.pay()
        self.age(payment)
        self.client.get(reverse("profile"))
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.EXPIRED)
        self.assertEqual(self.held(self.asha), set())

    def test_abandoned_payment_that_was_really_paid_is_booked_not_expired(self):
        payment = self.pay()
        self.customer_pays(payment)  # paid, but no webhook and no return ever arrived
        self.age(payment)
        self.client.get(reverse("profile"))
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertEqual(Booking.objects.count(), 1)

    def test_abandoned_payment_stays_open_if_razorpay_cannot_be_asked(self):
        payment = self.pay()
        self.age(payment)
        self.fake.fail_with = requests.exceptions.ConnectionError("down")
        self.client.get(reverse("profile"))
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CREATED)  # not sure yet: try again later

    def test_profile_updates_a_waiting_payment_that_razorpay_says_failed(self):
        payment = self.pay()
        self.fake.payments["pay_bad"] = {"id": "pay_bad", "order_id": payment.order_id, "status": "failed",
                                          "amount": 30000, "currency": "INR", "error_description": "OTP failed"}
        self.client.get(reverse("profile"))  # the failure was never reported by the browser or a webhook
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.FAILED)
        self.assertEqual(self.held(self.asha), set())

    def test_waiting_payment_can_be_cancelled_from_the_profile(self):
        payment = self.pay()
        page = self.client.get(reverse("profile"))
        self.assertContains(page, reverse("payment_cancel", args=[payment.pk]))
        self.assertContains(page, reverse("payment_pay", args=[payment.pk]))

    def test_recent_waiting_payment_is_left_alone(self):
        payment = self.pay()
        self.age(payment, minutes=0.5)  # 30 seconds past the hold: inside the one-minute grace
        self.client.get(reverse("profile"))
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CREATED)

    # Review fix: every Razorpay attempt keeps its transaction ID
    def test_failed_attempt_keeps_its_transaction_id_and_a_repeat_adds_nothing(self):
        payment = self.pay()
        failed = dict(self.customer_pays(payment, status="failed", pay_id="pay_bad_1"), error_description="Declined.")
        self.webhook("payment.failed", failed)
        self.webhook("payment.failed", failed)  # Razorpay may send the same event twice
        rows = list(payment.attempts.values_list("gateway_payment_id", "status", "failure_reason"))
        self.assertEqual(rows, [("pay_bad_1", "failed", "Declined.")])

    def test_a_failed_attempt_and_the_later_success_are_both_recorded(self):
        payment = self.pay()
        self.webhook("payment.failed", self.customer_pays(payment, status="failed", pay_id="pay_bad_1"))
        second = self.customer_pays(payment, pay_id="pay_good_2")
        self.webhook("payment.captured", second)
        payment.refresh_from_db()
        self.assertEqual(payment.transaction_id, "pay_good_2")  # the paid one stays on the order
        self.assertEqual(
            list(payment.attempts.values_list("gateway_payment_id", "status")),
            [("pay_bad_1", "failed"), ("pay_good_2", "captured")],
        )

    def test_sync_records_failed_attempts_found_at_razorpay(self):
        payment = self.pay()
        self.customer_pays(payment, status="failed", pay_id="pay_bad_9")
        self.client.get(reverse("payment_success", args=[payment.pk]))
        self.assertEqual(list(payment.attempts.values_list("gateway_payment_id", flat=True)), ["pay_bad_9"])

    def test_no_transaction_id_is_invented_when_razorpay_gave_none(self):
        payment = self.pay()
        self.client.post(reverse("payment_failed", args=[payment.pk]), {"reason": "Window closed."})
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.FAILED)
        self.assertEqual(payment.attempts.count(), 0)
