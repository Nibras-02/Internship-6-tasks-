"""Database tables for movie discovery."""
from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class NamedModel(models.Model):
    """Shared base for tables that only need a unique name."""

    name = models.CharField(max_length=100, unique=True)

    class Meta:
        abstract = True
        ordering = ["name"]

    def __str__(self):
        return self.name


class Genre(NamedModel):
    pass


class Language(NamedModel):
    pass


class City(NamedModel):
    class Meta(NamedModel.Meta):
        verbose_name_plural = "cities"


class Theater(models.Model):
    name = models.CharField(max_length=100)
    city = models.ForeignKey(City, on_delete=models.CASCADE, related_name="theaters")

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["name", "city"], name="unique_theater_in_city")
        ]

    def __str__(self):
        return f"{self.name}, {self.city}"


class Screen(models.Model):
    theater = models.ForeignKey(Theater, on_delete=models.CASCADE, related_name="screens")
    name = models.CharField(max_length=50)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["theater", "name"], name="unique_screen_in_theater")
        ]

    def __str__(self):
        return f"{self.theater} - {self.name}"


class Movie(models.Model):
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    language = models.ForeignKey(Language, on_delete=models.PROTECT, related_name="movies")
    genres = models.ManyToManyField(Genre, related_name="movies")
    release_date = models.DateField(db_index=True)
    rating = models.DecimalField(
        max_digits=3,
        decimal_places=1,
        default=0,
        db_index=True,
        validators=[MinValueValidator(0), MaxValueValidator(10)],
    )

    class Meta:
        ordering = ["title"]

    def __str__(self):
        return self.title


class Show(models.Model):
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="shows")
    screen = models.ForeignKey(Screen, on_delete=models.CASCADE, related_name="shows")
    start_time = models.DateTimeField()
    price = models.DecimalField(max_digits=8, decimal_places=2, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["start_time"]
        # Indexes make the common "shows of a movie / screen by time" lookups fast.
        indexes = [
            models.Index(fields=["movie", "start_time"], name="show_movie_time_idx"),
            models.Index(fields=["screen", "start_time"], name="show_screen_time_idx"),
        ]

    def __str__(self):
        return f"{self.movie} at {self.screen} ({self.start_time:%d %b %Y})"


class Booking(models.Model):
    """A simple booking record. Seats and payments are added in later tasks."""

    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        CANCELLED = "cancelled", "Cancelled"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bookings")
    show = models.ForeignKey(Show, on_delete=models.CASCADE, related_name="bookings")
    seat_count = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)])
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CONFIRMED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"], name="booking_user_time_idx"),
            models.Index(fields=["show", "status"], name="booking_show_status_idx"),
        ]

    def __str__(self):
        return f"Booking {self.pk} by {self.user}"


class MovieView(models.Model):
    """Remembers the last time a user opened a movie page."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="movie_views")
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="views")
    viewed_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-viewed_at"]
        constraints = [models.UniqueConstraint(fields=["user", "movie"], name="one_view_row_per_user_movie")]
        indexes = [models.Index(fields=["user", "-viewed_at"], name="view_user_time_idx")]

    def __str__(self):
        return f"{self.user} viewed {self.movie}"
