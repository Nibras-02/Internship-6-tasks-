"""Rules for reviews: who may write one, and the average rating."""
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Avg, Count
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone

from .models import Booking, Movie, Review


def watched_bookings(movie):
    """Confirmed bookings of this movie whose show has already finished."""
    minutes = movie.duration_minutes or Movie.DEFAULT_MINUTES
    return Booking.objects.filter(
        show__movie=movie,
        status=Booking.Status.CONFIRMED,
        show__start_time__lte=timezone.now() - timedelta(minutes=minutes),
    )


def has_watched(user, movie):
    return user.is_authenticated and watched_bookings(movie).filter(user=user).exists()


def update_rating(movie_id):
    """Recalculate the average from reviews that are not hidden."""
    totals = Review.objects.filter(movie_id=movie_id, is_hidden=False).aggregate(average=Avg("score"), count=Count("id"))
    average = totals["average"]
    if average is not None:
        average = Decimal(str(average)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    Movie.objects.filter(pk=movie_id).update(audience_rating=average, review_count=totals["count"])


# Runs after every review is added, edited or deleted, including from the admin.
@receiver([post_save, post_delete], sender=Review)
def review_changed(sender, instance, **kwargs):
    update_rating(instance.movie_id)
