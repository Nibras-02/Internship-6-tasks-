"""Query logic, kept apart from views so it is easy to read and test."""
from datetime import timedelta

from django.db.models import Case, Count, Exists, F, IntegerField, Min, OuterRef, Q, Subquery, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import BULK_PREFIX, Booking, Movie, MovieView, Review, Show

TIMING_FILTERS = {
    "morning": Q(start_time__hour__gte=6, start_time__hour__lt=12),
    "afternoon": Q(start_time__hour__gte=12, start_time__hour__lt=17),
    "evening": Q(start_time__hour__gte=17, start_time__hour__lt=21),
    "night": Q(start_time__hour__gte=21) | Q(start_time__hour__lt=6),
}


def matching_shows(data):
    """Upcoming shows that satisfy ALL the show-related filters together."""
    shows = Show.objects.filter(start_time__gte=timezone.now())
    if data.get("city"):
        shows = shows.filter(screen__theater__city=data["city"])
    if data.get("theater"):
        shows = shows.filter(screen__theater=data["theater"])
    if data.get("show_date"):
        shows = shows.filter(start_time__date=data["show_date"])
    if data.get("timing"):
        shows = shows.filter(TIMING_FILTERS[data["timing"]])
    return shows


def popularity_subquery():
    """Total seats in confirmed bookings for one movie."""
    totals = (
        Booking.objects.filter(show__movie=OuterRef("pk"), status=Booking.Status.CONFIRMED)
        .exclude(payment_reference__startswith=BULK_PREFIX)  # generated test data is not popularity
        .order_by()
        .values("show__movie")
        .annotate(total=Sum("seat_count"))
        .values("total")
    )
    return Coalesce(Subquery(totals, output_field=IntegerField()), 0)


def with_card_data(movies, shows=None):
    """Add what a movie card needs, without running extra queries per movie."""
    if shows is None:
        shows = matching_shows({})
    lowest_price = (
        shows.filter(movie=OuterRef("pk"))
        .order_by()
        .values("movie")
        .annotate(lowest=Min("price"))
        .values("lowest")
    )
    return (
        movies.annotate(min_price=Subquery(lowest_price))
        .select_related("language")
        .prefetch_related("genres")
    )


def search_movies(data):
    """Apply search, filters and sorting. `data` is the form's cleaned_data."""
    # "score" is the audience rating, or the TMDB rating while there are no reviews.
    movies = Movie.objects.filter(is_active=True).annotate(score=Coalesce("audience_rating", "rating"))

    if data.get("q"):
        movies = movies.filter(title__icontains=data["q"].strip())
    if data.get("genre"):
        movies = movies.filter(genres=data["genre"])
    if data.get("language"):
        movies = movies.filter(language=data["language"])
    if data.get("released_from"):
        movies = movies.filter(release_date__gte=data["released_from"])
    if data.get("released_to"):
        movies = movies.filter(release_date__lte=data["released_to"])
    if data.get("min_rating") is not None:
        movies = movies.filter(score__gte=data["min_rating"])

    shows = matching_shows(data)
    # EXISTS keeps each movie once, and all show filters apply to the SAME show.
    if any(data.get(name) for name in ("city", "theater", "show_date", "timing")):
        movies = movies.filter(Exists(shows.filter(movie=OuterRef("pk"))))

    movies = with_card_data(movies, shows)

    sort = data.get("sort") or "popularity"
    if sort == "newest":
        return movies.order_by("-release_date", "title", "pk")
    if sort == "rating":
        return movies.order_by("-score", "title", "pk")
    if sort == "price_low":
        return movies.order_by(F("min_price").asc(nulls_last=True), "title", "pk")
    if sort == "price_high":
        return movies.order_by(F("min_price").desc(nulls_last=True), "title", "pk")
    return movies.annotate(popularity=popularity_subquery()).order_by("-popularity", "-tmdb_popularity", "-rating", "title", "pk")


def recommend_movies(user, limit=4):
    """Suggest movies from the user's booking history and recently viewed movies.

    Score: a genre or language from a BOOKED movie counts 3, from a VIEWED one 1.
    Movies already booked are never suggested.
    """
    if not user.is_authenticated:
        return []

    booked_ids = list(
        Booking.objects.filter(user=user, status=Booking.Status.CONFIRMED)
        .values_list("show__movie_id", flat=True)[:20]
    )
    viewed_ids = list(MovieView.objects.filter(user=user).values_list("movie_id", flat=True)[:10])

    genre_score, language_score = {}, {}
    for ids, weight in ((set(booked_ids), 3), (set(viewed_ids), 1)):
        if not ids:
            continue
        for row in Movie.genres.through.objects.filter(movie_id__in=ids).values("genre_id").annotate(n=Count("id")):
            genre_score[row["genre_id"]] = genre_score.get(row["genre_id"], 0) + weight * row["n"]
        for row in Movie.objects.filter(pk__in=ids).order_by().values("language_id").annotate(n=Count("id")):
            language_score[row["language_id"]] = language_score.get(row["language_id"], 0) + weight * row["n"]

    # Never suggest a movie the user already booked (all of their bookings, not just the recent ones).
    all_booked = Booking.objects.filter(user=user, status=Booking.Status.CONFIRMED).values("show__movie_id")
    candidates = Movie.objects.filter(is_active=True).exclude(pk__in=all_booked)

    if not genre_score and not language_score:
        # New user with no history: show popular movies instead.
        popular = candidates.annotate(popularity=popularity_subquery())
        return list(with_card_data(popular).order_by("-popularity", "-tmdb_popularity", "-rating", "pk")[:limit])

    related = candidates.filter(
        Q(genres__in=genre_score.keys()) | Q(language_id__in=language_score.keys())
    ).values("pk")
    pool = list(
        with_card_data(Movie.objects.filter(pk__in=related, is_active=True)).order_by("-rating", "-release_date", "pk")[:200]
    )

    def score(movie):
        return sum(genre_score.get(g.pk, 0) for g in movie.genres.all()) + language_score.get(movie.language_id, 0)

    # sorted() is stable, so equal scores keep the rating / release date order.
    return sorted(pool, key=score, reverse=True)[:limit]


def cards_in_order(ids):
    """Load movie cards for the ids, keeping the order of the ids."""
    found = {movie.pk: movie for movie in with_card_data(Movie.objects.filter(pk__in=ids))}
    return [found[pk] for pk in ids]


def similar_movies(movie, limit=4):
    """Same language counts 3 points, each shared genre counts 2."""
    genre_ids = [genre.pk for genre in movie.genres.all()]
    ids = (
        Movie.objects.filter(is_active=True)
        .exclude(pk=movie.pk)
        .annotate(shared=Count("genres", filter=Q(genres__in=genre_ids), distinct=True))
        .filter(Q(shared__gt=0) | Q(language_id=movie.language_id))
        .annotate(
            match=F("shared") * 2
            + Case(When(language_id=movie.language_id, then=Value(3)), default=Value(0), output_field=IntegerField())
        )
        .order_by("-match", "-tmdb_popularity", "-rating", "pk")
        .values_list("pk", flat=True)[:limit]
    )
    return cards_in_order(list(ids))


def _recent_total(queryset, expression):
    """One number per movie, counted by the database."""
    totals = queryset.order_by().values("movie_ref").annotate(total=expression).values("total")
    return Coalesce(Subquery(totals, output_field=IntegerField()), 0)


def trending_movies(limit=4, days=7):
    """Activity in the last week: a booked seat 3 points, a review 2, a page view 1.
    TMDB popularity decides ties, so the row is useful even on a new site."""
    since = timezone.now() - timedelta(days=days)
    seats = Booking.objects.filter(
        show__movie=OuterRef("pk"), status=Booking.Status.CONFIRMED, created_at__gte=since
    ).exclude(payment_reference__startswith=BULK_PREFIX).annotate(movie_ref=F("show__movie"))
    reviews = Review.objects.filter(movie=OuterRef("pk"), is_hidden=False, created_at__gte=since).annotate(movie_ref=F("movie"))
    views = MovieView.objects.filter(movie=OuterRef("pk"), viewed_at__gte=since).annotate(movie_ref=F("movie"))
    ids = (
        Movie.objects.filter(is_active=True)
        .annotate(
            heat=_recent_total(seats, Sum("seat_count")) * 3
            + _recent_total(reviews, Count("id")) * 2
            + _recent_total(views, Count("id"))
        )
        .order_by("-heat", "-tmdb_popularity", "-rating", "pk")
        .values_list("pk", flat=True)[:limit]
    )
    return cards_in_order(list(ids))


def recently_released(limit=4, days=60):
    today = timezone.localdate()
    movies = Movie.objects.filter(is_active=True, release_date__lte=today, release_date__gte=today - timedelta(days=days))
    return list(with_card_data(movies).order_by("-release_date", "-tmdb_popularity", "pk")[:limit])


def featured_movie(recommended):
    """The movie for the large banner: prefer one that has a wide picture."""
    for movie in recommended:
        if movie.backdrop_url:
            return movie, True
    showing = with_card_data(
        Movie.objects.filter(Exists(matching_shows({}).filter(movie=OuterRef("pk"))), is_active=True)
    ).order_by("-tmdb_popularity", "-rating", "pk")
    return showing.exclude(backdrop_url="").first() or showing.first(), False


def popular_genres(limit=8):
    """(id, name) of the genres with the most movies, for the quick filter buttons."""
    return list(
        Movie.genres.through.objects.filter(movie__is_active=True)
        .values_list("genre_id", "genre__name")
        .annotate(total=Count("id"))
        .order_by("-total", "genre__name")[:limit]
    )
