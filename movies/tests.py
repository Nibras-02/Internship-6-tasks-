"""One or more tests for every Task 1 requirement:  python manage.py test"""
from datetime import datetime, time, timedelta

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from .models import Booking, City, Genre, Language, Movie, MovieView, Screen, Show, Theater
from .services import recommend_movies, search_movies


class DiscoveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.action = Genre.objects.create(name="Action")
        cls.comedy = Genre.objects.create(name="Comedy")
        cls.english = Language.objects.create(name="English")
        cls.hindi = Language.objects.create(name="Hindi")
        cls.kochi = City.objects.create(name="Kochi")
        cls.chennai = City.objects.create(name="Chennai")
        cls.kochi_theater = Theater.objects.create(name="A", city=cls.kochi)
        cls.chennai_theater = Theater.objects.create(name="B", city=cls.chennai)
        cls.kochi_screen = Screen.objects.create(theater=cls.kochi_theater, name="1")
        cls.chennai_screen = Screen.objects.create(theater=cls.chennai_theater, name="1")
        today = timezone.localdate()
        cls.tomorrow = today + timedelta(days=1)

        def movie(title, language, genres, age, rating):
            m = Movie.objects.create(
                title=title, language=language, rating=rating, release_date=today - timedelta(days=age)
            )
            m.genres.set(genres)
            return m

        cls.alpha = movie("Alpha Strike", cls.english, [cls.action], 100, 6.0)
        cls.beta = movie("Beta Laughs", cls.hindi, [cls.comedy], 5, 9.0)
        cls.gamma = movie("Gamma Force", cls.english, [cls.action, cls.comedy], 50, 7.5)

        def show(m, screen, hour, price, day=cls.tomorrow):
            start = timezone.make_aware(datetime.combine(day, time(hour, 0)))
            return Show.objects.create(movie=m, screen=screen, start_time=start, price=price)

        cls.alpha_show = show(cls.alpha, cls.kochi_screen, 10, 200)  # Kochi, morning
        show(cls.alpha, cls.chennai_screen, 19, 220)  # Chennai, evening
        cls.beta_show = show(cls.beta, cls.kochi_screen, 19, 100)  # Kochi, evening
        show(cls.gamma, cls.chennai_screen, 22, 300)  # Chennai, night
        show(cls.gamma, cls.kochi_screen, 10, 50, day=today - timedelta(days=2))  # past show

        cls.user = User.objects.create_user("tester")

    def titles(self, **data):
        return [m.title for m in search_movies(data)]

    def test_search_ignores_case(self):
        self.assertEqual(self.titles(q="alpha"), ["Alpha Strike"])

    def test_genre_and_language(self):
        self.assertCountEqual(self.titles(genre=self.action), ["Alpha Strike", "Gamma Force"])
        self.assertEqual(self.titles(language=self.hindi), ["Beta Laughs"])

    def test_city_and_theater(self):
        self.assertCountEqual(self.titles(city=self.kochi), ["Alpha Strike", "Beta Laughs"])
        self.assertCountEqual(self.titles(theater=self.chennai_theater), ["Alpha Strike", "Gamma Force"])

    def test_show_filters_must_match_the_same_show(self):
        # Alpha plays in Kochi (morning) and in the evening (Chennai), but not both at once.
        self.assertEqual(self.titles(city=self.kochi, timing="evening"), ["Beta Laughs"])

    def test_every_timing_and_show_date(self):
        self.assertEqual(self.titles(timing="morning"), ["Alpha Strike"])
        self.assertEqual(self.titles(timing="afternoon"), [])
        self.assertEqual(self.titles(timing="night"), ["Gamma Force"])
        self.assertEqual(len(self.titles(show_date=self.tomorrow)), 3)

    def test_release_date_and_rating(self):
        since = timezone.localdate() - timedelta(days=60)
        self.assertCountEqual(self.titles(released_from=since), ["Beta Laughs", "Gamma Force"])
        self.assertEqual(self.titles(released_to=since), ["Alpha Strike"])
        self.assertCountEqual(self.titles(min_rating=7.5), ["Beta Laughs", "Gamma Force"])

    def test_all_sort_orders(self):
        Booking.objects.create(user=self.user, show=self.alpha_show, seat_count=5)
        Booking.objects.create(
            user=self.user, show=self.beta_show, seat_count=50, status=Booking.Status.CANCELLED
        )
        self.assertEqual(self.titles(sort="popularity")[0], "Alpha Strike")  # cancelled ignored
        self.assertEqual(self.titles(sort="newest"), ["Beta Laughs", "Gamma Force", "Alpha Strike"])
        self.assertEqual(self.titles(sort="rating"), ["Beta Laughs", "Gamma Force", "Alpha Strike"])
        self.assertEqual(self.titles(sort="price_low"), ["Beta Laughs", "Alpha Strike", "Gamma Force"])
        self.assertEqual(self.titles(sort="price_high"), ["Gamma Force", "Alpha Strike", "Beta Laughs"])

    def test_count_changes_with_filters(self):
        url = reverse("movie_list")
        self.assertContains(self.client.get(url), "<strong>3</strong> movies found")
        response = self.client.get(url, {"language": self.hindi.pk}, HTTP_X_REQUESTED_WITH="fetch")
        self.assertContains(response, "<strong>1</strong> movie found")
        self.assertNotContains(response, "<html")

    def test_pagination_keeps_filters(self):
        for number in range(10):
            Movie.objects.create(title=f"Extra {number}", language=self.english, release_date=timezone.localdate())
        response = self.client.get(reverse("movie_list"), {"q": "extra", "page": 2})
        self.assertEqual(len(response.context["page"]), 2)
        self.assertContains(response, "?q=extra&amp;page=1")

    def test_bad_input_does_not_crash(self):
        response = self.client.get(
            reverse("movie_list"),
            {"genre": "abc", "released_from": "nope", "min_rating": "99", "sort": "x", "page": "zzz"},
        )
        self.assertContains(response, "Some filters were invalid")

    def test_viewing_a_movie_is_recorded_once(self):
        self.client.force_login(self.user)
        url = reverse("movie_detail", args=[self.alpha.pk])
        self.client.get(url)
        self.client.get(url)
        self.assertEqual(MovieView.objects.filter(user=self.user, movie=self.alpha).count(), 1)

    def test_recommendations_from_bookings(self):
        Booking.objects.create(user=self.user, show=self.alpha_show)
        titles = [m.title for m in recommend_movies(self.user)]
        self.assertEqual(titles[0], "Gamma Force")  # same genre and language
        self.assertNotIn("Alpha Strike", titles)  # already booked

    def test_recommendations_from_recently_viewed(self):
        MovieView.objects.create(user=self.user, movie=self.beta)
        self.assertEqual(recommend_movies(self.user)[0].title, "Beta Laughs")

    def test_recommendations_for_new_and_logged_out_users(self):
        self.assertEqual(len(recommend_movies(self.user)), 3)
        self.assertNotContains(self.client.get(reverse("movie_list")), "Recommended for You")

    def test_signup(self):
        response = self.client.post(
            reverse("signup"),
            {"username": "newperson", "email": "new@example.com", "password1": "x9!long-pass-77", "password2": "x9!long-pass-77"},
        )
        self.assertRedirects(response, reverse("movie_list"))

    def test_query_count_does_not_grow_with_movies(self):
        def count_queries():
            with CaptureQueriesContext(connection) as ctx:
                self.client.get(reverse("movie_list"))
            return len(ctx)

        before = count_queries()
        for number in range(20):
            m = Movie.objects.create(title=f"More {number}", language=self.english, release_date=timezone.localdate())
            m.genres.add(self.action)
        self.assertEqual(count_queries(), before)
