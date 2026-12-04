"""Tests for Task 3: movie management, trailers, reviews and recommendations."""
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
    Booking, CastMember, City, Genre, Language, Movie, MoviePoster, MovieView,
    Review, ReviewReport, Screen, Show, Theater,
)
from .services import recently_released, search_movies, similar_movies, trending_movies
from .youtube import video_id

VIDEO = "dQw4w9WgXcQ"


class Setup(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.english = Language.objects.create(name="English")
        cls.hindi = Language.objects.create(name="Hindi")
        cls.action = Genre.objects.create(name="Action")
        cls.drama = Genre.objects.create(name="Drama")
        theater = Theater.objects.create(name="T", city=City.objects.create(name="Kochi"))
        cls.screen = Screen.objects.create(theater=theater, name="1")
        cls.movie = cls.make("Main", cls.english, [cls.action], rating=6)
        cls.viewer = User.objects.create_user("viewer")
        cls.other = User.objects.create_user("other")

    @classmethod
    def make(cls, title, language, genres, rating=5, age=10, **extra):
        movie = Movie.objects.create(
            title=title, language=language, rating=rating,
            release_date=timezone.localdate() - timedelta(days=age), **extra,
        )
        movie.genres.set(genres)
        return movie

    def book(self, user, hours_ago, movie=None, **extra):
        show = Show.objects.create(
            movie=movie or self.movie, screen=self.screen,
            start_time=timezone.now() - timedelta(hours=hours_ago), price=100,
        )
        return Booking.objects.create(user=user, show=show, **extra)

    def review_url(self):
        return reverse("edit_review", args=[self.movie.pk])

    def detail(self):
        return self.client.get(reverse("movie_detail", args=[self.movie.pk]))

    def post_review(self, user, score=8, text="Good film"):
        self.client.force_login(user)
        return self.client.post(self.review_url(), {"score": score, "text": text})


class ReviewRuleTests(Setup):
    def test_no_booking_cannot_review(self):
        self.post_review(self.viewer)
        self.assertFalse(Review.objects.exists())

    def test_future_or_still_running_show_cannot_review(self):
        self.book(self.viewer, hours_ago=-24)
        self.book(self.viewer, hours_ago=1)  # started, not finished
        self.post_review(self.viewer)
        self.assertFalse(Review.objects.exists())

    def test_cancelled_booking_cannot_review(self):
        self.book(self.viewer, hours_ago=24, status=Booking.Status.CANCELLED)
        self.post_review(self.viewer)
        self.assertFalse(Review.objects.exists())

    def test_logged_out_user_is_sent_to_login(self):
        response = self.client.post(self.review_url(), {"score": 8, "text": "x"})
        self.assertIn(reverse("login"), response.url)

    def test_watched_user_reviews_then_edits_without_a_duplicate(self):
        self.book(self.viewer, hours_ago=24)
        self.post_review(self.viewer, 8)
        self.post_review(self.viewer, 4, "Changed my mind")
        review = Review.objects.get()
        self.assertEqual((review.score, review.text), (4, "Changed my mind"))
        self.movie.refresh_from_db()
        self.assertEqual((float(self.movie.audience_rating), self.movie.review_count), (4.0, 1))
        self.assertContains(self.client.get(self.review_url()), "Edit your review")

    def test_score_must_be_1_to_10(self):
        self.book(self.viewer, hours_ago=24)
        self.post_review(self.viewer, 11)
        self.assertFalse(Review.objects.exists())

    def test_average_updates_on_add_and_delete(self):
        for user, score in ((self.viewer, 9), (self.other, 6)):
            self.book(user, hours_ago=24)
            self.post_review(user, score)
        self.movie.refresh_from_db()
        self.assertEqual((float(self.movie.audience_rating), self.movie.review_count), (7.5, 2))
        Review.objects.all().delete()
        self.movie.refresh_from_db()
        self.assertEqual((self.movie.audience_rating, self.movie.review_count), (None, 0))
        self.assertEqual(self.movie.display_rating, 6)  # back to the TMDB rating

    def test_verified_badge_follows_the_booking(self):
        booking = self.book(self.viewer, hours_ago=24)
        self.post_review(self.viewer)
        self.assertContains(self.detail(), "Verified viewer")
        booking.status = Booking.Status.CANCELLED
        booking.save()
        self.assertNotContains(self.detail(), "Verified viewer")

    def test_review_text_cannot_inject_html(self):
        self.book(self.viewer, hours_ago=24)
        self.post_review(self.viewer, text="<script>alert(1)</script>")
        self.assertNotContains(self.detail(), "<script>alert(1)</script>")


class ReportTests(Setup):
    def setUp(self):
        self.review = Review.objects.create(movie=self.movie, user=self.viewer, score=2, text="Rude words")
        self.url = reverse("report_review", args=[self.review.pk])

    def test_report_once_per_user(self):
        self.client.force_login(self.other)
        for _ in range(2):
            self.client.post(self.url, {"reason": "abuse", "note": ""})
        self.assertEqual(ReviewReport.objects.count(), 1)

    def test_cannot_report_your_own_review(self):
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_admin_hides_a_reported_review(self):
        ReviewReport.objects.create(review=self.review, user=self.other, reason="abuse")
        self.client.force_login(User.objects.create_superuser("boss"))
        self.client.post(
            reverse("admin:movies_reviewreport_changelist"),
            {"action": "hide_review", "_selected_action": [ReviewReport.objects.get().pk]},
        )
        self.review.refresh_from_db()
        self.movie.refresh_from_db()
        self.assertTrue(self.review.is_hidden)
        self.assertEqual(self.movie.review_count, 0)
        self.assertTrue(ReviewReport.objects.get().resolved)
        self.assertNotContains(self.detail(), "Rude words")


class TrailerAndPageTests(Setup):
    def test_youtube_links_are_accepted(self):
        for link in (
            VIDEO, f"https://www.youtube.com/watch?v={VIDEO}&t=5", f"https://youtu.be/{VIDEO}",
            f"https://www.youtube.com/embed/{VIDEO}", f"https://youtube.com/shorts/{VIDEO}",
        ):
            self.assertEqual(video_id(link), VIDEO, link)

    def test_other_input_is_rejected(self):
        for link in (
            f"https://evil.com/watch?v={VIDEO}", f"https://youtube.com.evil.com/watch?v={VIDEO}",
            "javascript:alert(1)", "<iframe src=x></iframe>", f"https://youtu.be/{VIDEO}\"onload=",
        ):
            with self.assertRaises(ValueError, msg=link):
                video_id(link)

    def test_page_shows_safe_embed_posters_certificate_and_cast(self):
        Movie.objects.filter(pk=self.movie.pk).update(trailer_youtube_id=VIDEO, certificate="UA 13+", duration_minutes=120)
        MoviePoster.objects.create(movie=self.movie, image_url="https://example.com/a.jpg")
        MoviePoster.objects.create(movie=self.movie, image_url="https://example.com/b.jpg")
        self.movie.cast.create(member=CastMember.objects.create(name="Asha Actor"), character="Hero")
        response = self.detail()
        for text in (
            f"https://www.youtube-nocookie.com/embed/{VIDEO}", "sandbox=", "strict-origin-when-cross-origin",
            "a.jpg", "b.jpg", "UA 13+", "120 min", "Asha Actor",
        ):
            self.assertContains(response, text)

    def test_bad_stored_value_is_never_embedded(self):
        Movie.objects.filter(pk=self.movie.pk).update(trailer_youtube_id='"><script>')
        self.assertNotContains(self.detail(), "<iframe")


class AdminTests(Setup):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser("boss"))

    def test_every_management_page_opens(self):
        for name in ("movie", "genre", "language", "castmember", "theater", "screen", "show", "review", "reviewreport"):
            self.assertEqual(self.client.get(reverse(f"admin:movies_{name}_changelist")).status_code, 200, name)
        self.assertContains(self.client.get(reverse("admin:movies_movie_change", args=[self.movie.pk])), "YouTube trailer")

    def movie_data(self, trailer):
        data = {
            "title": "Main", "description": "Long text", "language": self.english.pk, "genres": [self.action.pk],
            "release_date": "2026-01-01", "rating": "6", "certificate": "A", "duration_minutes": "99",
            "tmdb_popularity": "0", "is_active": "on", "trailer": trailer, "poster_url": "", "tmdb_id": "",
        }
        for prefix in ("cast", "posters"):
            data.update({f"{prefix}-TOTAL_FORMS": "0", f"{prefix}-INITIAL_FORMS": "0"})
        return data

    def test_admin_saves_only_the_video_id(self):
        url = reverse("admin:movies_movie_change", args=[self.movie.pk])
        self.client.post(url, self.movie_data(f"https://youtu.be/{VIDEO}"))
        self.movie.refresh_from_db()
        self.assertEqual((self.movie.trailer_youtube_id, self.movie.certificate), (VIDEO, "A"))
        response = self.client.post(url, self.movie_data("https://evil.com/x"))
        self.assertContains(response, "Paste a YouTube link")


class RecommendationTests(Setup):
    def test_similar_prefers_same_language_and_genre(self):
        both = self.make("Both", self.english, [self.action])
        language_only = self.make("LanguageOnly", self.english, [self.drama])
        genre_only = self.make("GenreOnly", self.hindi, [self.action])
        self.make("Unrelated", self.hindi, [self.drama])
        self.make("Hidden", self.english, [self.action], is_active=False)
        self.assertEqual(similar_movies(self.movie), [both, language_only, genre_only])

    def test_trending_follows_recent_activity(self):
        popular = self.make("Popular", self.hindi, [self.drama], tmdb_popularity=999)
        quiet = self.make("Booked", self.hindi, [self.drama])
        self.assertEqual(trending_movies()[0], popular)  # nothing happened yet
        self.book(self.viewer, hours_ago=-24, movie=quiet, seat_count=2)
        MovieView.objects.create(user=self.viewer, movie=quiet)
        self.assertEqual(trending_movies()[0], quiet)

    def test_recently_released_leaves_out_old_and_future(self):
        new = self.make("New", self.english, [self.drama], age=1)
        self.make("Old", self.english, [self.drama], age=200)
        self.make("Future", self.english, [self.drama], age=-5)
        self.assertEqual(recently_released(), [new, self.movie])

    def test_rating_filter_and_sort_use_audience_rating(self):
        loved = self.make("Loved", self.english, [self.drama], rating=2)
        Review.objects.create(movie=loved, user=self.viewer, score=10, text="x")
        self.assertEqual([m.title for m in search_movies({"min_rating": 9})], ["Loved"])
        self.assertEqual(search_movies({"sort": "rating"})[0], loved)

    def test_home_page_shows_the_sections(self):
        response = self.client.get(reverse("movie_list"))
        self.assertContains(response, "Trending now")
        self.assertContains(response, "Recently released")


class ImportExtrasTests(Setup):
    def fake_get(self, path, **params):
        if path == "/genre/movie/list":
            return {"genres": []}
        if path == "/discover/movie":
            if params["with_original_language"] != "ml":
                return {"results": []}
            return {"results": [{"id": 5, "title": "Imported", "release_date": str(timezone.localdate()),
                                 "poster_path": "/p.jpg"}]}
        return {
            "runtime": 101,
            "videos": {"results": [
                {"site": "YouTube", "type": "Teaser", "key": "aaaaaaaaaaa", "official": True},
                {"site": "YouTube", "type": "Trailer", "key": VIDEO},
            ]},
            "release_dates": {"results": [{"iso_3166_1": "IN", "release_dates": [{"certification": "U/A 13+"}]}]},
            "credits": {"cast": [{"id": 1, "name": "A Person", "character": "Lead", "profile_path": "/f.jpg"}]},
            "images": {"posters": [{"file_path": "/1.jpg"}, {"file_path": "/2.jpg"}]},
        }

    def run_import(self):
        with mock.patch("movies.tmdb.get", side_effect=self.fake_get):
            call_command("import_movies", stdout=StringIO())

    def test_import_fills_trailer_cast_certificate_posters(self):
        self.run_import()
        movie = Movie.objects.get(tmdb_id=5)
        self.assertEqual((movie.trailer_youtube_id, movie.certificate, movie.duration_minutes), (VIDEO, "UA 13+", 101))
        self.assertEqual(movie.cast.get().member.name, "A Person")
        self.assertEqual(movie.posters.count(), 2)

    def test_running_again_keeps_admin_changes(self):
        self.run_import()
        Movie.objects.filter(tmdb_id=5).update(certificate="A")
        self.run_import()
        movie = Movie.objects.get(tmdb_id=5)
        self.assertEqual((movie.certificate, movie.cast.count(), movie.posters.count()), ("A", 1, 2))


class DemoCommandTests(Setup):
    def test_demo_watched_unlocks_a_review(self):
        call_command("demo_watched", "viewer", "Main", stdout=StringIO())
        call_command("demo_watched", "viewer", "Main", stdout=StringIO())
        self.assertEqual(Booking.objects.count(), 1)
        self.post_review(self.viewer)
        self.assertEqual(Review.objects.count(), 1)
