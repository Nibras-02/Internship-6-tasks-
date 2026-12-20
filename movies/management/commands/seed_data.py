"""Fill the database with made-up sample data:  python manage.py seed_data"""
import random
from datetime import datetime, time, timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import get_random_string

from django.contrib.auth.models import User

from movies.scheduling import ScreenSchedule
from movies.models import Booking, City, Genre, Language, Movie, MovieView, Screen, Show, Theater

GENRES = ["Action", "Comedy", "Drama", "Thriller", "Romance", "Sci-Fi", "Horror", "Family"]
LANGUAGES = ["English", "Hindi", "Malayalam", "Tamil", "Telugu"]
CITIES = {
    "Chennai": ["Marina Screens", "Anchor Cinemas"],
    "Kochi": ["Harbour Talkies", "Lakeside Cineplex"],
    "Kottayam": ["Riverside Movies"],
    "Bengaluru": ["Garden City Screens", "Metro Frames"],
}
FIRST = ["Silent", "Golden", "Last", "Hidden", "Crimson", "Distant", "Midnight", "Broken"]
SECOND = ["Harbour", "Promise", "Signal", "Monsoon", "Journey", "Orbit", "Letter", "Empire"]
DEMO_USER = "demo_viewer"


class Command(BaseCommand):
    help = "Create sample movies, theaters, shows and a demo user."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete movie data first, then recreate it")

    @transaction.atomic
    def handle(self, *args, **options):
        if Movie.objects.exists():
            if not options["reset"]:
                self.stdout.write("Movies already exist. Use --reset to delete and recreate movie data.")
                return
            # Deleting movies and cities also deletes their shows, bookings and views.
            Movie.objects.all().delete()
            City.objects.all().delete()

        rng = random.Random(42)  # same data every time
        genres = [Genre.objects.get_or_create(name=n)[0] for n in GENRES]
        languages = [Language.objects.get_or_create(name=n)[0] for n in LANGUAGES]

        screens = []
        for city_name, theaters in CITIES.items():
            city = City.objects.create(name=city_name)
            for theater_name in theaters:
                theater = Theater.objects.create(name=theater_name, city=city)
                screens += [Screen.objects.create(theater=theater, name=f"Screen {i}") for i in (1, 2)]

        today = timezone.localdate()
        titles = rng.sample([f"The {a} {b}" for a in FIRST for b in SECOND], 48)
        shows = []
        schedule = ScreenSchedule(timezone.now())
        for title in titles:
            movie = Movie.objects.create(
                title=title,
                description=f"{title} is a made-up film used as sample data.",
                language=rng.choice(languages),
                release_date=today - timedelta(days=rng.randint(0, 365)),
                rating=round(rng.uniform(4.0, 9.5), 1),
            )
            movie.genres.set(rng.sample(genres, rng.randint(1, 3)))
            for _ in range(rng.randint(4, 10)):
                for _attempt in range(20):  # look for a time when the screen is free
                    start = timezone.make_aware(datetime.combine(
                        today + timedelta(days=rng.randint(1, 30)),
                        time(rng.choice([9, 11, 13, 15, 18, 20, 22]), rng.choice([0, 30])),
                    ))
                    screen = rng.choice(screens)
                    if schedule.reserve(screen, start, movie):
                        shows.append(
                            Show(movie=movie, screen=screen, start_time=start,
                                 price=rng.choice([120, 150, 180, 220, 250, 300]))
                        )
                        break
        Show.objects.bulk_create(shows)

        # A demo user with history, so "Recommended for You" has something to use.
        user, created = User.objects.get_or_create(username=DEMO_USER)
        password = None
        if created:
            password = get_random_string(12)
            user.set_password(password)
            user.save()

        all_shows = list(Show.objects.all())
        for show in rng.sample(all_shows, 60):
            other, _ = User.objects.get_or_create(username=f"sample_{rng.randint(1, 10)}")
            Booking.objects.create(user=other, show=show, seat_count=rng.randint(1, 5))
        for show in rng.sample(all_shows, 2):
            Booking.objects.create(user=user, show=show, seat_count=2)
        for movie in rng.sample(list(Movie.objects.all()), 3):
            MovieView.objects.get_or_create(user=user, movie=movie)

        self.stdout.write(self.style.SUCCESS(f"Created {len(titles)} movies and {len(shows)} shows."))
        if password:
            self.stdout.write(f"Demo login -> username: {DEMO_USER}  password: {password}  (note it down)")
        else:
            self.stdout.write(f"{DEMO_USER} already exists (reset with: python manage.py changepassword {DEMO_USER})")
