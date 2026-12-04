"""For testing reviews: pretend a user already watched a movie.

    python manage.py demo_watched YOUR_USERNAME "Movie title"
"""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from movies.models import BookedSeat, Booking, Movie, Screen, Show
from movies.reviews import has_watched


class Command(BaseCommand):
    help = "TEST DATA: add a finished, booked show so that a user can review a movie."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("title", help="Movie title, or part of it")

    def handle(self, *args, **options):
        user = get_user_model().objects.filter(username=options["username"]).first()
        if not user:
            raise CommandError("No user with that username.")
        movies = Movie.objects.filter(is_active=True, title__icontains=options["title"])
        movie = movies.filter(title__iexact=options["title"]).first() or movies.first()
        if not movie:
            raise CommandError("No movie with that title.")
        screen = Screen.objects.first()
        if not screen:
            raise CommandError("No theaters yet. Run: python manage.py seed_data")
        if has_watched(user, movie):
            self.stdout.write(f"{user} has already watched {movie.title}.")
            return
        with transaction.atomic():
            show = Show.objects.create(
                movie=movie, screen=screen, start_time=timezone.now() - timedelta(days=1), price=150
            )
            booking = Booking.objects.create(user=user, show=show, payment_reference="DEMO-WATCHED")
            BookedSeat.objects.create(booking=booking, show=show, label="A1")
        self.stdout.write(self.style.SUCCESS(f"Done. {user} can now review {movie.title}."))
