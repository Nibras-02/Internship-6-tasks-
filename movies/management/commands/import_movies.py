"""Import recent real movies from TMDB:  python manage.py import_movies --hide-sample"""
import random
from datetime import date, datetime, time, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from movies import tmdb
from movies.models import Genre, Language, Movie, Screen, Show

LANGUAGES = {"ml": "Malayalam", "ta": "Tamil", "hi": "Hindi", "te": "Telugu", "en": "English"}
GENRE_NAMES = {"Science Fiction": "Sci-Fi"}  # match the names already in the database
SAMPLE_TEXT = "is a made-up film used as sample data."


class Command(BaseCommand):
    help = "Import recent movies from TMDB and give them sample show timings."

    def add_arguments(self, parser):
        parser.add_argument("--months", type=int, default=4, help="How far back release dates may go")
        parser.add_argument("--per-language", type=int, default=12, help="Movies per language (max 20)")
        parser.add_argument("--hide-sample", action="store_true", help="Hide the made-up sample movies")

    def handle(self, *args, **options):
        if not Screen.objects.exists():
            raise CommandError("No theaters yet. Run: python manage.py seed_data")
        try:
            found = self.download(options["months"], min(options["per_language"], 20))
        except tmdb.TMDBError as error:
            raise CommandError(str(error))
        if not found:
            raise CommandError("TMDB returned no movies. Try a larger --months value.")

        with transaction.atomic():  # save everything or nothing
            added = sum(self.save_movie(item) for item in found)
            shows = self.add_shows([item["id"] for item in found])
            hidden = 0
            if options["hide_sample"]:
                # Hidden, not deleted, so old bookings and tickets keep working.
                hidden = Movie.objects.filter(
                    tmdb_id__isnull=True, description__endswith=SAMPLE_TEXT, is_active=True
                ).update(is_active=False)

        self.stdout.write(self.style.SUCCESS(
            f"Imported {len(found)} movies ({added} new), added {shows} shows, hid {hidden} sample movies."
        ))

    def download(self, months, per_language):
        """Fetch everything first, so a network error changes nothing."""
        today = timezone.localdate()
        genres = {g["id"]: g["name"] for g in tmdb.get("/genre/movie/list", language="en-US")["genres"]}
        movies = []
        for code, language in LANGUAGES.items():
            results = tmdb.get(
                "/discover/movie",
                with_original_language=code,
                region="IN",
                include_adult="false",
                sort_by="popularity.desc",
                language="en-US",
                **{
                    "primary_release_date.gte": today - timedelta(days=30 * months),
                    "primary_release_date.lte": today,
                },
            )["results"]
            usable = [m for m in results if m.get("poster_path") and m.get("release_date") and not m.get("adult")]
            for item in usable[:per_language]:
                details = tmdb.get(f"/movie/{item['id']}", language="en-US")
                item["runtime"] = details.get("runtime") or None
                item["language_name"] = language
                item["genre_names"] = [
                    GENRE_NAMES.get(genres[i], genres[i]) for i in item.get("genre_ids", []) if i in genres
                ]
                movies.append(item)
            self.stdout.write(f"{language}: {len(usable[:per_language])} movies")
        return movies

    def save_movie(self, item):
        movie, created = Movie.objects.update_or_create(
            tmdb_id=item["id"],  # running the command again updates instead of duplicating
            defaults={
                "title": item["title"][:200],
                "description": item.get("overview") or "",
                "language": Language.objects.get_or_create(name=item["language_name"])[0],
                "release_date": date.fromisoformat(item["release_date"]),
                "rating": round(item.get("vote_average") or 0, 1),
                "poster_url": tmdb.IMAGE_URL + item["poster_path"],
                "duration_minutes": item["runtime"],
                "tmdb_popularity": item.get("popularity") or 0,
            },
        )
        movie.genres.set([Genre.objects.get_or_create(name=name)[0] for name in item["genre_names"]])
        return created

    def add_shows(self, tmdb_ids):
        """Show timings are made up: TMDB does not know local theater schedules."""
        screens = list(Screen.objects.all())
        today = timezone.localdate()
        new_shows = []
        for movie in Movie.objects.filter(tmdb_id__in=tmdb_ids):
            if movie.shows.filter(start_time__gt=timezone.now()).exists():
                continue
            for _ in range(random.randint(5, 9)):
                start = datetime.combine(
                    today + timedelta(days=random.randint(1, 21)),
                    time(random.choice([9, 11, 13, 15, 18, 20, 22]), random.choice([0, 30])),
                )
                new_shows.append(Show(
                    movie=movie,
                    screen=random.choice(screens),
                    start_time=timezone.make_aware(start),
                    price=random.choice([120, 150, 180, 220, 250, 300]),
                ))
        Show.objects.bulk_create(new_shows)
        return len(new_shows)
