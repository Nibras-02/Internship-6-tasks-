from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.staticfiles import finders
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import razorpay_gateway as gateway
from .forms import CheckoutForm, MovieFilterForm, ReportForm, ReviewForm, SeatForm, SignupForm
from .booking import recover_pending_emails
from .models import Booking, Movie, MovieView, Payment, Review, ReviewReport, Show
from .payments import cancel_booking, end_payment, start_payment
from .reviews import has_watched, watched_bookings
from .seats import MAX_SEATS, SEAT_ROWS, BookingError, current_hold, hold_seats, release_seats, seat_states
from .services import (
    featured_movie,
    popular_genres,
    matching_shows,
    recently_released,
    recommend_movies,
    search_movies,
    similar_movies,
    trending_movies,
)
from .tickets import build_ticket_pdf

MOVIES_PER_PAGE = 8


def movie_list(request):
    form = MovieFilterForm(request.GET)
    form.is_valid()  # invalid values are left out of cleaned_data and shown as errors
    paginator = Paginator(search_movies(form.cleaned_data), MOVIES_PER_PAGE)
    page = paginator.get_page(request.GET.get("page"))

    # Keep the filters in the pagination links.
    params = request.GET.copy()
    params.pop("page", None)
    context = {"form": form, "page": page, "query": params.urlencode()}

    # JavaScript asks for just the results area when a filter changes.
    if request.headers.get("x-requested-with") == "fetch":
        return render(request, "movies/partials/results.html", context)

    context["recommended"] = recommend_movies(request.user)
    context["trending"] = trending_movies()
    context["recent"] = recently_released()
    context["genres"] = [(pk, name) for pk, name, _ in popular_genres()]
    context["selected_genre"] = form.cleaned_data.get("genre")
    # The banner is only for the front page, not for search results or later pages.
    context["searching"] = any(request.GET.values())  # keep the search panel open
    context["more_open"] = any(
        value for key, value in request.GET.items() if key not in ("q", "sort", "page")
    )
    context["sort"] = request.GET.get("sort") or "popularity"
    if not context["searching"]:
        context["featured"], context["picked_for_you"] = featured_movie(context["recommended"])
    return render(request, "movies/movie_list.html", context)


def movie_detail(request, pk):
    movie = get_object_or_404(Movie.objects.filter(is_active=True).select_related("language").prefetch_related("genres"), pk=pk)
    if request.user.is_authenticated:
        # One row per user and movie; saving again refreshes viewed_at.
        MovieView.objects.update_or_create(user=request.user, movie=movie)
    shows = (
        matching_shows({})
        .filter(movie=movie)
        .select_related("screen__theater__city")
        .order_by("start_time")  # every upcoming show, not just the first 30
    )
    reviews = (
        Review.objects.filter(movie=movie, is_hidden=False)
        .select_related("user")
        .annotate(verified=Exists(watched_bookings(movie).filter(user=OuterRef("user"))))
    )
    own_review = None
    if request.user.is_authenticated:
        own_review = Review.objects.filter(movie=movie, user=request.user).first()
    context = {
        "movie": movie,
        "shows": shows,
        "cast": movie.cast.select_related("member")[:12],
        "posters": movie.posters.all()[:6],
        "reviews": Paginator(reviews, 10).get_page(request.GET.get("reviews")),
        "own_review": own_review,
        "can_review": has_watched(request.user, movie),
        "similar": similar_movies(movie),
    }
    return render(request, "movies/movie_detail.html", context)


@login_required
def edit_review(request, pk):
    """Write a review, or change the one you already wrote."""
    movie = get_object_or_404(Movie, pk=pk, is_active=True)
    # Checked on the server, so typing the address by hand does not get around it.
    if not has_watched(request.user, movie):
        messages.error(request, "You can review a movie only after booking it and after the show has finished.")
        return redirect("movie_detail", pk=movie.pk)
    review = Review.objects.filter(movie=movie, user=request.user).first()
    is_new = review is None
    form = ReviewForm(request.POST or None, instance=review or Review(movie=movie, user=request.user))
    if request.method == "POST" and form.is_valid():
        # update_or_create: a double click cannot create two reviews.
        Review.objects.update_or_create(movie=movie, user=request.user, defaults=form.cleaned_data)
        messages.success(request, "Your review was saved.")
        return redirect("movie_detail", pk=movie.pk)
    return render(request, "movies/review_form.html", {"movie": movie, "form": form, "is_new": is_new})


@login_required
def report_review(request, pk):
    review = get_object_or_404(
        Review.objects.select_related("movie", "user").exclude(user=request.user),
        pk=pk, is_hidden=False, movie__is_active=True,
    )
    form = ReportForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        ReviewReport.objects.get_or_create(review=review, user=request.user, defaults=form.cleaned_data)
        messages.success(request, "Thank you. An admin will check this review.")
        return redirect("movie_detail", pk=review.movie.pk)
    return render(request, "movies/report_form.html", {"review": review, "form": form})


def signup(request):
    form = SignupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.save())
        return redirect("movie_list")
    return render(request, "registration/signup.html", {"form": form})


def bookable_show(show_id):
    return get_object_or_404(
        Show.objects.select_related("movie", "screen__theater__city"),
        pk=show_id, start_time__gt=timezone.now(), movie__is_active=True,
    )


@never_cache
@login_required
def book_show(request, show_id):
    """Step 1: pick seats. Submitting holds them for 2 minutes."""
    show = bookable_show(show_id)
    form = SeatForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            hold_seats(request.user, show, form.cleaned_data["seats"])
        except BookingError as error:
            form.add_error(None, str(error))
        else:
            return redirect("checkout", show_id=show.pk)

    state = seat_states(request.user, show)
    selected = set(request.POST.getlist("seats")) if request.method == "POST" else set(state["mine"])

    def seat(label):
        status = "booked" if label in state["booked"] else "reserved" if label in state["reserved"] else "available"
        return {"label": label, "status": status, "checked": status == "available" and label in selected}

    context = {
        "show": show, "form": form, "state": state, "max_seats": MAX_SEATS,
        "rows": [[seat(label) for label in row] for row in SEAT_ROWS],
    }
    return render(request, "movies/book_show.html", context)


@never_cache
@login_required
def seat_status(request, show_id):
    """Asked by the seat page every few seconds for live availability."""
    return JsonResponse(seat_states(request.user, bookable_show(show_id)))


@never_cache
@login_required
def checkout(request, show_id):
    """Step 2: review the held seats, then pay in the Razorpay window."""
    show = bookable_show(show_id)
    form = CheckoutForm(request.POST or None, initial={"email": request.user.email})
    if request.method == "POST" and form.is_valid():
        # Nothing is booked here. We save a Payment and ask Razorpay for an order, then show the
        # payment window. The booking is created only after the payment is verified (payment_views.py).
        try:
            payment, _ = start_payment(request.user, show, form.cleaned_data["email"])
        except BookingError as error:
            messages.error(request, str(error))
            return redirect("book_show", show_id=show.pk)
        try:
            gateway.create_order(payment)
        except (gateway.PaymentConfigError, gateway.GatewayError) as error:
            end_payment(payment.pk, Payment.Status.FAILED, str(error))  # also releases the seats
            messages.error(request, f"{error} Your seats were released, so please choose them again.")
            return redirect("book_show", show_id=show.pk)
        return redirect("payment_pay", payment_id=payment.pk)

    seats, seconds_left = current_hold(request.user, show)
    if not seats:
        messages.error(request, "Your seat hold has ended, so the seats were released. Please choose again.")
        return redirect("book_show", show_id=show.pk)
    context = {
        "show": show, "form": form, "seats": seats,
        "seconds_left": seconds_left, "total": show.price * len(seats),
    }
    return render(request, "movies/checkout.html", context)


@require_POST
@login_required
def release_hold(request, show_id):
    show = bookable_show(show_id)
    release_seats(request.user, show)
    messages.success(request, "Your seats were released.")
    return redirect("book_show", show_id=show.pk)


@login_required
def booking_history(request):
    recover_pending_emails()  # re-queues ticket emails that were lost while the queue was down
    bookings = (
        Booking.objects.filter(user=request.user)
        .select_related("show__movie", "show__screen__theater__city")
        .prefetch_related("seats")
        .order_by("-created_at", "-pk")
    )
    page = Paginator(bookings, 10).get_page(request.GET.get("page"))
    return render(request, "movies/booking_history.html", {"page": page})


@require_POST
@login_required
def cancel_my_booking(request, reference):
    """A customer cancels their own booking, until CANCELLATION_CUTOFF_MINUTES before the show.

    The cutoff is checked here on the server, not only by hiding the button. The money goes back
    through Razorpay; if Razorpay fails, nothing is cancelled and the customer can try again.
    """
    booking = get_object_or_404(Booking.objects.select_related("show"), reference=reference, user=request.user)
    if booking.status != Booking.Status.CONFIRMED:
        messages.error(request, "This booking is already cancelled.")
    elif not booking.can_cancel:
        messages.error(
            request,
            f"Too late to cancel: bookings can be cancelled up to {settings.CANCELLATION_CUTOFF_MINUTES} minutes before the show starts.",
        )
    else:
        try:
            _, refund_id = cancel_booking(booking.pk, gateway.refund_payment)
        except (gateway.GatewayError, gateway.PaymentConfigError):
            messages.error(request, "The refund could not be made right now, so your booking was NOT cancelled. Please try again in a moment.")
        else:
            messages.success(
                request,
                f"Booking {booking.reference} cancelled." + (" Your refund was sent to your original payment method." if refund_id else ""),
            )
    return redirect(request.POST.get("next") if request.POST.get("next") in ("/profile/", "/bookings/") else "booking_history")


@login_required
def download_ticket(request, reference):
    # Filtering by user means nobody can download another person's ticket.
    booking = get_object_or_404(
        Booking.objects.select_related("user", "show__movie__language", "show__screen__theater__city")
        .filter(seats__isnull=False)
        .distinct(),
        reference=reference,
        user=request.user,
        status=Booking.Status.CONFIRMED,
    )
    response = HttpResponse(build_ticket_pdf(booking), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="ticket-{booking.reference}.pdf"'
    return response


def verify_ticket(request, token):
    """Opened by scanning the QR code. Shows no personal details."""
    booking = (
        Booking.objects.filter(verification_token=token)
        .select_related("show__movie", "show__screen__theater__city")
        .prefetch_related("seats")
        .first()
    )
    valid = bool(booking) and booking.status == Booking.Status.CONFIRMED
    return render(
        request, "movies/verify.html", {"booking": booking, "valid": valid}, status=200 if booking else 404
    )


@require_POST
@login_required
def check_in_ticket(request, token):
    """Theater staff scan the QR code, then press "Mark as entered". A ticket can be used only once."""
    if not request.user.has_perm("movies.change_booking"):
        raise PermissionDenied
    booking = get_object_or_404(Booking, verification_token=token)
    if booking.status != Booking.Status.CONFIRMED:
        messages.error(request, "This booking is cancelled, so it cannot be used.")
    elif Booking.objects.filter(pk=booking.pk, checked_in_at__isnull=True).update(checked_in_at=timezone.now()):
        # The UPDATE only matches an unused ticket, so two scanners at once cannot both succeed.
        messages.success(request, "Entry recorded. Welcome!")
    else:
        messages.error(request, "This ticket was already used.")
    return redirect("verify_ticket", token=token)


def about(request):
    # Shows the official TMDB logo if you have saved it in movies/static/movies/.
    logo = finders.find("movies/tmdb-logo.svg")
    return render(request, "movies/about.html", {"has_logo": bool(logo)})
