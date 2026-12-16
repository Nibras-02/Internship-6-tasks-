"""Tests for the TMDB import. TMDB itself is replaced by fake answers."""
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import tmdb
from .models import Booking, City, Language, Movie, Screen, Show, Theater


def fake_get(path, **params):
    if path == "/genre/movie/list":
        return {"genres": [{"id": 878, "name": "Science Fiction"}]}
    if path == "/discover/movie":
        if params["with_original_language"] != "ml":
            return {"results": []}
        return {"results": [
            {"id": 11, "title": "Real Film", "overview": "A story.", "release_date": str(timezone.localdate()),
             "vote_average": 7.456, "popularity": 50.0, "poster_path": "/p.jpg", "genre_ids": [878]},
            {"id": 12, "title": "No Poster", "release_date": str(timezone.localdate()), "poster_path": None},
        ]}
    return {"runtime": 130}


class ImportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        theater = Theater.objects.create(name="T", city=City.objects.create(name="Kochi"))
        screen = Screen.objects.create(theater=theater, name="1")
        cls.sample = Movie.objects.create(
            title="The Sample", language=Language.objects.create(name="English"),
            release_date=timezone.localdate(),
            description="The Sample is a made-up film used as sample data.",
        )
        cls.show = Show.objects.create(movie=cls.sample, screen=screen, start_time=timezone.now() + timedelta(days=1), price=100)
        cls.user = User.objects.create_user("u")
        cls.booking = Booking.objects.create(user=cls.user, show=cls.show)

    def run_import(self, *args):
        with mock.patch("movies.tmdb.get", side_effect=fake_get):
            call_command("import_movies", *args, stdout=StringIO())

    def test_import_saves_real_details_and_shows(self):
        self.run_import()
        movie = Movie.objects.get(tmdb_id=11)
        self.assertEqual((movie.title, movie.language.name, movie.duration_minutes), ("Real Film", "Malayalam", 130))
        self.assertEqual(float(movie.rating), 7.5)
        self.assertEqual([g.name for g in movie.genres.all()], ["Sci-Fi"])
        self.assertTrue(movie.poster_url.endswith("/p.jpg"))
        self.assertTrue(movie.shows.exists())
        self.assertFalse(Movie.objects.filter(tmdb_id=12).exists())  # no poster, skipped

    def test_upcoming_movies_are_imported_with_shows_after_release(self):
        seen = {}
        future = timezone.localdate() + timedelta(days=40)

        def upcoming_get(path, **params):
            if path == "/discover/movie":
                seen.update(params)
                if params["with_original_language"] == "ml":
                    return {"results": [{"id": 21, "title": "Future Film", "release_date": str(future),
                                         "poster_path": "/f.jpg", "genre_ids": []}]}
                return {"results": []}
            return fake_get(path, **params)

        with mock.patch("movies.tmdb.get", side_effect=upcoming_get):
            call_command("import_movies", "--upcoming-months", "3", stdout=StringIO())
        self.assertGreater(seen["primary_release_date.lte"], timezone.localdate())
        movie = Movie.objects.get(tmdb_id=21)
        self.assertTrue(movie.shows.exists())
        self.assertTrue(all(show.start_time.date() >= future for show in movie.shows.all()))

    def test_default_import_looks_only_at_released_movies(self):
        seen = {}

        def spy(path, **params):
            if path == "/discover/movie":
                seen.update(params)
            return fake_get(path, **params)

        with mock.patch("movies.tmdb.get", side_effect=spy):
            call_command("import_movies", stdout=StringIO())
        self.assertEqual(seen["primary_release_date.lte"], timezone.localdate())

    def test_running_twice_does_not_duplicate(self):
        self.run_import()
        shows = Show.objects.count()
        self.run_import()
        self.assertEqual(Movie.objects.filter(tmdb_id=11).count(), 1)
        self.assertEqual(Show.objects.count(), shows)

    def test_sample_movies_are_hidden_but_bookings_remain(self):
        self.run_import("--hide-sample")
        self.assertTrue(Booking.objects.filter(pk=self.booking.pk).exists())
        response = self.client.get(reverse("movie_list"))
        self.assertContains(response, "Real Film")
        self.assertNotContains(response, "The Sample")
        self.assertEqual(self.client.get(reverse("movie_detail", args=[self.sample.pk])).status_code, 404)
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("booking_history")), "The Sample")
        self.assertEqual(self.client.get(reverse("book_show", args=[self.show.pk])).status_code, 404)

    def test_network_error_changes_nothing(self):
        with mock.patch("movies.tmdb.get", side_effect=tmdb.TMDBError("Could not reach TMDB")):
            with self.assertRaises(CommandError):
                call_command("import_movies", "--hide-sample", stdout=StringIO())
        self.sample.refresh_from_db()
        self.assertTrue(self.sample.is_active)

    @override_settings(TMDB_READ_TOKEN="")
    def test_missing_token_gives_a_clear_message(self):
        with self.assertRaisesMessage(CommandError, "TMDB_READ_TOKEN is empty"):
            call_command("import_movies", stdout=StringIO())

    @override_settings(TMDB_READ_TOKEN="secret-token")
    def test_token_is_sent_in_a_header_not_the_address(self):
        with mock.patch("movies.tmdb.urlopen", side_effect=OSError("offline")) as opened:
            with self.assertRaises(tmdb.TMDBError):
                tmdb.get("/discover/movie")
        request = opened.call_args.args[0]
        self.assertNotIn("secret-token", request.full_url)
        self.assertEqual(request.get_header("Authorization"), "Bearer secret-token")

    def test_credits_page_has_the_notice(self):
        self.assertContains(self.client.get(reverse("about")), "not endorsed or certified by TMDB")
