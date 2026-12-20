"""Keeps generated shows from overlapping on one screen (used by seed_data and import_movies)."""
from datetime import timedelta

from .models import Show, show_length


class ScreenSchedule:
    """Remembers which times are taken on each screen."""

    def __init__(self, since):
        self.taken = {}  # screen id -> list of (start, end)
        for show in Show.objects.filter(start_time__gte=since - timedelta(hours=12)).select_related("movie"):
            self.taken.setdefault(show.screen_id, []).append((show.start_time, show.end_time))

    def is_free(self, screen, start, movie):
        end = start + show_length(movie)
        return all(end <= other_start or start >= other_end for other_start, other_end in self.taken.get(screen.pk, []))

    def reserve(self, screen, start, movie):
        """True and remembers the slot if it is free, otherwise False and nothing changes."""
        if not self.is_free(screen, start, movie):
            return False
        self.taken.setdefault(screen.pk, []).append((start, start + show_length(movie)))
        return True

