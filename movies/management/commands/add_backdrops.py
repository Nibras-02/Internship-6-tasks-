"""Add the wide banner picture to movies imported earlier:  python manage.py add_backdrops"""
from django.core.management.base import BaseCommand, CommandError

from movies import tmdb
from movies.models import Movie


class Command(BaseCommand):
    help = "Fetch missing banner pictures from TMDB."

    def handle(self, *args, **options):
        added = 0
        for movie in Movie.objects.filter(tmdb_id__isnull=False, backdrop_url="", is_active=True):
            try:
                path = tmdb.get(f"/movie/{movie.tmdb_id}", language="en-US").get("backdrop_path")
            except tmdb.TMDBError as error:
                if not added:  # no token or no connection: the other requests would fail too
                    raise CommandError(str(error))
                self.stderr.write(f"Skipped {movie.title}: {error}")
                continue
            if path:
                Movie.objects.filter(pk=movie.pk).update(backdrop_url=tmdb.BACKDROP_URL + path)
                added += 1
        self.stdout.write(self.style.SUCCESS(f"Added {added} banner pictures."))
