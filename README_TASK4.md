# Task 4: Razorpay payments (test mode)

## How it works
1. **Choose seats** -> the seats are held (Task 5).
2. **Pay with Razorpay** (`checkout` view) -> a `Payment` row is saved as "created", the hold is stretched
   to 35 minutes, our server asks Razorpay for an **order** (the amount to pay), and the pay page opens
   Razorpay's payment window. **No booking exists yet.**
3. The customer pays inside Razorpay's window. Then the result reaches our server in two independent ways:
   * **Browser return** `POST /payments/<id>/verify/`: the browser hands us `razorpay_order_id`,
     `razorpay_payment_id`, `razorpay_signature`. We check the signature (HMAC-SHA256 of
     `order_id|payment_id`, keyed with our Key Secret). The browser is still not trusted: our server then
     **asks Razorpay** for that payment and books only if it is `captured`, belongs to our order and has
     exactly the amount we asked for.
   * **Webhook** `POST /payments/webhook/`: the RAW body is checked with HMAC-SHA256 and our webhook secret
     (header `X-Razorpay-Signature`). Wrong or missing signature -> 400. A good one runs the same
     "ask Razorpay, then book" step. CSRF is switched off for this one view only.
4. `confirm_payment()` locks the Payment row and creates the Booking **once**. A repeated webhook, or the
   browser return plus the webhook, finds the payment already "paid" and does nothing. The transaction ID
   (`pay_...`) is unique in the database and the Payment has at most one Booking.
5. **Failed** payment (`payment.failed` webhook): status "failed", seats released. **Cancel** button:
   status "cancelled", seats released. **Abandoned** (nobody paid for 30 minutes, found when the profile
   opens): "expired", seats released. **Retry** on the profile holds the same seats again if still free,
   and makes a new order.
6. If the customer pays again after a failure and the seats are still free, they are booked. If the seats
   were taken meanwhile, the money is refunded automatically (status "refunded").
7. History: `/profile/` shows every payment (order ID, transaction ID, status, amount, booking) and every
   booking. `/admin/` has a read-only Payments list.

## Files
`movies/models.py` (Payment) | `movies/payments.py` (rules, no Razorpay) | `movies/razorpay_gateway.py` (Razorpay calls)
`movies/payment_views.py` (pay, verify, status, cancel, retry, webhook, profile) | `movies/views.py` (checkout)
`movies/templates/movies/pay.html` (payment window) | `movies/templates/movies/profile.html` (history)
Tests: `movies/test_payments.py` (rules), `movies/test_razorpay.py` (whole flow with a fake Razorpay).

## Keys (never in Git)
Razorpay Dashboard -> switch to **Test mode** -> Account & Settings -> API Keys -> Generate Key.
The Key Secret is shown once: save it straight into `.env`, never in chat or screenshots.
Local `.env` (already ignored by Git):
```
RAZORPAY_KEY_ID=rzp_test_...
RAZORPAY_KEY_SECRET=...
RAZORPAY_WEBHOOK_SECRET=any long text you choose
```
Live site: Vercel > your project > Settings > Environment Variables > add the same three names, then redeploy.
The code refuses any Key ID that does not start with `rzp_test_`.

## Webhook
Razorpay cannot reach `localhost`, so on your laptop the browser return does the verification (and reports
failed attempts to the server, which asks Razorpay before it frees the seats) and the webhook is optional. On the live site: Razorpay Dashboard (Test mode) -> Account & Settings -> Webhooks ->
Add: URL `https://internship-6-tasks.vercel.app/payments/webhook/`, secret = your `RAZORPAY_WEBHOOK_SECRET`,
events `payment.authorized`, `payment.captured`, `payment.failed`, `order.paid`.

## Test payments (Razorpay test mode, for you and for evaluators)
No real money moves in test mode. Do **not** scan the UPI QR code with a real UPI app.
In Razorpay's window choose **Card**:
* Card `4718 6091 0820 4366` (Visa credit) or `5104 0600 0000 0008` (Mastercard debit),
  any future expiry date, any CVV.
* OTP page: a random OTP of **4 to 10 digits** makes the payment **succeed**; an OTP of **fewer than 4 digits**
  makes it **fail**.
* More test cards and details: https://razorpay.com/docs/payments/payments/test-cards

## What only real keys can check
That Razorpay accepts our order request, that the payment window opens and returns the three values,
that the real webhook arrives with a valid signature, and that a real refund call succeeds.
Everything else is covered by `python manage.py test`.
