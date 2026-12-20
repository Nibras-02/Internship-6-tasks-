"""Import recent real movies from TMDB:  python manage.py import_movies --hide-sample"""
import random
from datetime import date, datetime, time, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from movies import tmdb
from movies.scheduling import ScreenSchedule
from movies.models import YOUTUBE_ID, CastMember, Genre, Language, Movie, MovieCast, MoviePoster, Screen, Show

LANGUAGES = {"ml": "Malayalam", "ta": "Tamil", "hi": "Hindi", "te": "Telugu", "en": "English"}
GENRE_NAMES = {"Science Fiction": "Sci-Fi"}  # match the names already in the database
SAMPLE_TEXT = "is a made-up film used as sample data."
# Indian certificates as TMDB writes them, mapped to our choices.
CERTIFICATES = {
    "U": "U", "UA": "UA", "U/A": "UA", "A": "A", "S": "S",
    "UA7+": "UA 7+", "U/A7+": "UA 7+", "UA13+": "UA 13+", "U/A13+": "UA 13+", "UA16+": "UA 16+", "U/A16+": "UA 16+",
}
CAST_PER_MOVIE = 8
POSTERS_PER_MOVIE = 5


def get_details(tmdb_id):
    """One request that also brings the trailer, cast, certificate and posters."""
    languages = ",".join(LANGUAGES) + ",null"
    return tmdb.get(
        f"/movie/{tmdb_id}",
        language="en-US",
        append_to_response="videos,credits,release_dates,images",
        include_video_language=languages,
        include_image_language=languages,
    )


def pick_trailer(details):
    videos = [
        v for v in details.get("videos", {}).get("results", [])
        if v.get("site") == "YouTube" and v.get("type") in ("Trailer", "Teaser") and YOUTUBE_ID.fullmatch(v.get("key", ""))
    ]
    videos.sort(key=lambda v: (v["type"] != "Trailer", not v.get("official")))
    return videos[0]["key"] if videos else ""


def pick_certificate(details):
    for country in details.get("release_dates", {}).get("results", []):
        if country.get("iso_3166_1") == "IN":
            for release in country.get("release_dates", []):
                code = release.get("certification", "").replace(" ", "").upper()
                if code in CERTIFICATES:
                    return CERTIFICATES[code]
    return ""


def save_extras(movie, details):
    """Fill only what is missing, so changes made in the admin are kept."""
    movie.trailer_youtube_id = movie.trailer_youtube_id or pick_trailer(details)
    movie.certificate = movie.certificate or pick_certificate(details)
    movie.duration_minutes = movie.duration_minutes or details.get("runtime") or None
    if not movie.backdrop_url and details.get("backdrop_path"):
        movie.backdrop_url = tmdb.BACKDROP_URL + details["backdrop_path"]
    movie.save(update_fields=["trailer_youtube_id", "certificate", "duration_minutes", "backdrop_url"])

    if not movie.cast.exists():
        for order, person in enumerate(details.get("credits", {}).get("cast", [])[:CAST_PER_MOVIE]):
            photo = person.get("profile_path")
            member, _ = CastMember.objects.get_or_create(
                tmdb_id=person["id"],
                defaults={"name": person["name"][:150], "photo_url": tmdb.PHOTO_URL + photo if photo else ""},
            )
            MovieCast.objects.get_or_create(
                movie=movie, member=member,
                defaults={"character": (person.get("character") or "")[:200], "order": order},
            )

    if not movie.posters.exists():
        for order, poster in enumerate(details.get("images", {}).get("posters", [])[:POSTERS_PER_MOVIE]):
            MoviePoster.objects.get_or_create(
                movie=movie, image_url=tmdb.IMAGE_URL + poster["file_path"], defaults={"order": order}
            )


class Command(BaseCommand):
    help = "Import recent movies from TMDB and give them sample show timings."

    def add_arguments(self, parser):
        parser.add_argument("--months", type=int, default=4, help="How far back release dates may go")
        parser.add_argument("--upcoming-months", type=int, default=0, help="Also import movies that release up to this many months from now")
        parser.add_argument("--per-language", type=int, default=12, help="Movies per language (max 20)")
        parser.add_argument("--hide-sample", action="store_true", help="Hide the made-up sample movies")

    def handle(self, *args, **options):
        if not Screen.objects.exists():
            raise CommandError("No theaters yet. Run: python manage.py seed_data")
        try:
            found = self.download(options["months"], min(options["per_language"], 20), options["upcoming_months"])
            older = self.download_missing([item["id"] for item in found])
        except tmdb.TMDBError as error:
            raise CommandError(str(error))
        if not found:
            raise CommandError("TMDB returned no movies. Try a larger --months value.")

        with transaction.atomic():  # save everything or nothing
            added = sum(self.save_movie(item) for item in found)
            for movie, details in older:
                save_extras(movie, details)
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

    def download(self, months, per_language, upcoming_months=0):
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
                    "primary_release_date.lte": today + timedelta(days=30 * upcoming_months),
                },
            )["results"]
            usable = [m for m in results if m.get("poster_path") and m.get("release_date") and not m.get("adult")]
            for item in usable[:per_language]:
                details = get_details(item["id"])
                item["details"] = details
                item["runtime"] = details.get("runtime") or None
                item["language_name"] = language
                item["genre_names"] = [
                    GENRE_NAMES.get(genres[i], genres[i]) for i in item.get("genre_ids", []) if i in genres
                ]
                movies.append(item)
            self.stdout.write(f"{language}: {len(usable[:per_language])} movies")
        return movies

    def download_missing(self, listed_ids):
        """Movies imported earlier that are no longer listed still need trailers and cast."""
        older = Movie.objects.filter(tmdb_id__isnull=False, trailer_youtube_id="", cast__isnull=True).exclude(
            tmdb_id__in=listed_ids
        )
        found = []
        for movie in older:
            try:
                found.append((movie, get_details(movie.tmdb_id)))
            except tmdb.TMDBError as error:
                self.stderr.write(f"Skipped {movie.title}: {error}")
        return found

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
        save_extras(movie, item["details"])
        return created

    def add_shows(self, tmdb_ids):
        """Show timings are made up: TMDB does not know local theater schedules."""
        screens = list(Screen.objects.all())
        today = timezone.localdate()
        new_shows = []
        schedule = ScreenSchedule(timezone.now())
        for movie in Movie.objects.filter(tmdb_id__in=tmdb_ids):
            if movie.shows.filter(start_time__gt=timezone.now()).exists():
                continue
            # Shows of a movie that is not out yet start on its release day, not before.
            first_day = max(today + timedelta(days=1), movie.release_date)
            for _ in range(random.randint(5, 9)):
                for _attempt in range(20):  # look for a time when the screen is free
                    start = timezone.make_aware(datetime.combine(
                        first_day + timedelta(days=random.randint(0, 20)),
                        time(random.choice([9, 11, 13, 15, 18, 20, 22]), random.choice([0, 30])),
                    ))
                    screen = random.choice(screens)
                    if schedule.reserve(screen, start, movie):
                        new_shows.append(Show(
                            movie=movie, screen=screen, start_time=start,
                            price=random.choice([120, 150, 180, 220, 250, 300]),
                        ))
                        break
        Show.objects.bulk_create(new_shows)
        return len(new_shows)
