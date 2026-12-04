from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.staticfiles import finders
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .booking import MAX_SEATS, SEAT_ROWS, BookingError, create_booking
from .forms import BookingForm, MovieFilterForm, ReportForm, ReviewForm, SignupForm
from .models import Booking, Movie, MovieView, Review, ReviewReport, Show
from .reviews import has_watched, watched_bookings
from .services import (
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
        .order_by("start_time")[:30]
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


@login_required
def book_show(request, show_id):
    show = get_object_or_404(
        Show.objects.select_related("movie", "screen__theater__city"), pk=show_id, start_time__gt=timezone.now(), movie__is_active=True
    )
    form = BookingForm(request.POST or None, initial={"email": request.user.email})
    selected = request.POST.getlist("seats")
    if request.method == "POST" and form.is_valid():
        try:
            booking = create_booking(request.user, show, form.cleaned_data["seats"], form.cleaned_data["email"])
        except BookingError as error:
            form.add_error(None, str(error))
        else:
            messages.success(
                request,
                f"Booking {booking.reference} confirmed. Your ticket will be emailed to {booking.email}. "
                "You can also download it below.",
            )
            return redirect("booking_history")

    taken = set(show.booked_seats.values_list("label", flat=True))
    rows = [
        [{"label": label, "taken": label in taken, "checked": label in selected} for label in row]
        for row in SEAT_ROWS
    ]
    return render(request, "movies/book_show.html", {"show": show, "form": form, "rows": rows, "max_seats": MAX_SEATS})


@login_required
def booking_history(request):
    bookings = (
        Booking.objects.filter(user=request.user)
        .select_related("show__movie", "show__screen__theater__city")
        .prefetch_related("seats")
        .order_by("-created_at", "-pk")
    )
    page = Paginator(bookings, 10).get_page(request.GET.get("page"))
    return render(request, "movies/booking_history.html", {"page": page})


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


def about(request):
    # Shows the official TMDB logo if you have saved it in movies/static/movies/.
    logo = finders.find("movies/tmdb-logo.svg")
    return render(request, "movies/about.html", {"has_logo": bool(logo)})
