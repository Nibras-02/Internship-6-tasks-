"""The redesigned pages: theme switch, site name, banner and genre buttons."""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import City, Genre, Language, Movie, Screen, Show, Theater


class DesignTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        language = Language.objects.create(name="Tamil")
        cls.movie = Movie.objects.create(title="Lantern Night", language=language, release_date=timezone.localdate(), tmdb_id=5)
        cls.drama = Genre.objects.create(name="Drama")
        cls.movie.genres.add(cls.drama)
        theater = Theater.objects.create(name="Harbour", city=City.objects.create(name="Kochi"))
        screen = Screen.objects.create(theater=theater, name="Screen 1")
        Show.objects.create(movie=cls.movie, screen=screen, start_time=timezone.now() + timedelta(days=1), price=120)

    def test_name_theme_switch_and_banner(self):
        page = self.client.get(reverse("movie_list"))
        for text in ["CineVerse", 'data-theme="dark"', 'id="theme-toggle"', "Featured now", "Book tickets", "Drama"]:
            self.assertContains(page, text)

    def test_search_panel_is_closed_until_asked_for(self):
        self.assertContains(self.client.get(reverse("movie_list")), 'id="find" class="finder"')
        page = self.client.get(reverse("movie_list"), {"sort": "rating", "city": ""})
        self.assertContains(page, 'id="find" class="finder open"')
        self.assertContains(page, 'value="rating" checked')

    def test_no_banner_for_search_results(self):
        page = self.client.get(reverse("movie_list"), {"genre": self.drama.pk})
        self.assertNotContains(page, "Featured now")
        self.assertContains(page, f'data-genre="{self.drama.pk}" class="active"')

    @patch("movies.tmdb.get", return_value={"backdrop_path": "/wide.jpg"})
    def test_missing_banner_pictures_are_added_once(self, get):
        call_command("add_backdrops", stdout=StringIO())
        call_command("add_backdrops", stdout=StringIO())
        self.movie.refresh_from_db()
        self.assertEqual(self.movie.backdrop_url, "https://image.tmdb.org/t/p/w1280/wide.jpg")
        self.assertEqual(get.call_count, 1)
        self.assertContains(self.client.get(reverse("movie_list")), self.movie.backdrop_url)
