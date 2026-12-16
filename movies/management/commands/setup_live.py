"""Prepare the online database. Safe to run again: existing data is left alone.

Reads ADMIN_USERNAME, ADMIN_PASSWORD and (optional) DEMO_PASSWORD from the
environment, so no password is ever written in the code.
"""
import os

from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from movies.management.commands.seed_data import CITIES, DEMO_USER
from movies.models import City, Movie, Screen, Show, Theater


class Command(BaseCommand):
    help = "Create theaters, import movies and create the accounts for the live site."

    def handle(self, *args, **options):
        self.add_theaters()
        self.add_movies()
        self.add_backdrops()
        self.add_admin()
        self.add_demo_viewer()
        self.add_test_bookings()

    def add_test_bookings(self):
        """BULK_BOOKINGS=100000 adds test data once; BULK_BOOKINGS=delete removes it."""
        count = os.environ.get("BULK_BOOKINGS", "")
        if count == "delete":
            call_command("seed_bulk_bookings", delete=True, stdout=self.stdout)
        elif count.isdigit() and int(count) > 0:
            call_command("seed_bulk_bookings", count=int(count), if_missing=True, stdout=self.stdout)

    @transaction.atomic
    def add_theaters(self):
        if Screen.objects.exists():
            return
        for city_name, theaters in CITIES.items():
            city, _ = City.objects.get_or_create(name=city_name)
            for theater_name in theaters:
                theater, _ = Theater.objects.get_or_create(name=theater_name, city=city)
                for number in (1, 2):
                    Screen.objects.get_or_create(theater=theater, name=f"Screen {number}")
        self.stdout.write("Created sample theaters and screens.")

    def add_movies(self):
        """REFRESH_MOVIES=1 imports again (newer and upcoming movies) even if movies already exist."""
        refresh = os.environ.get("REFRESH_MOVIES") == "1"
        if not refresh and Show.objects.filter(movie__tmdb_id__isnull=False, start_time__gt=timezone.now()).exists():
            return
        try:
            if refresh:
                call_command("import_movies", "--upcoming-months", "4", "--per-language", "20", stdout=self.stdout)
            else:
                call_command("import_movies", stdout=self.stdout)
        except CommandError as error:  # the site should still deploy if TMDB is unreachable
            self.stderr.write(f"Movies were not imported: {error}")

    def add_backdrops(self):
        try:
            call_command("add_backdrops", stdout=self.stdout, stderr=self.stderr)
        except CommandError as error:  # the site should still deploy if TMDB is unreachable
            self.stderr.write(f"Banner pictures were not added: {error}")

    def add_admin(self):
        username, password = os.environ.get("ADMIN_USERNAME"), os.environ.get("ADMIN_PASSWORD")
        if username and password and not User.objects.filter(username=username).exists():
            User.objects.create_superuser(username, password=password)
            self.stdout.write("Created the admin account.")

    def add_demo_viewer(self):
        """A test account that has already "watched" one movie, so reviews can be tried."""
        password = os.environ.get("DEMO_PASSWORD")
        movie = Movie.objects.filter(is_active=True, tmdb_id__isnull=False).order_by("-tmdb_popularity").first()
        if not password or not movie or User.objects.filter(username=DEMO_USER).exists():
            return
        User.objects.create_user(DEMO_USER, password=password)
        call_command("demo_watched", DEMO_USER, movie.title, stdout=self.stdout)
