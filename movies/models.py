"""Database tables for movie discovery."""
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator, URLValidator
from django.db import models
from django.utils import timezone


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


# A YouTube video id is exactly 11 of these characters.
YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")


class Movie(models.Model):
    class Certificate(models.TextChoices):
        U = "U", "U"
        UA = "UA", "UA"
        UA7 = "UA 7+", "UA 7+"
        UA13 = "UA 13+", "UA 13+"
        UA16 = "UA 16+", "UA 16+"
        A = "A", "A"
        S = "S", "S"

    DEFAULT_MINUTES = 150  # used when the duration is unknown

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

    # Filled in for movies imported from TMDB.
    tmdb_id = models.PositiveIntegerField(unique=True, null=True, blank=True)
    poster_url = models.URLField(blank=True)
    backdrop_url = models.URLField("wide picture", blank=True, help_text="Shown in the large banner.")
    duration_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    tmdb_popularity = models.FloatField(default=0)
    is_active = models.BooleanField("shown on the site", default=True, db_index=True)

    certificate = models.CharField("age certificate", max_length=10, blank=True, choices=Certificate.choices)
    # Only the video id is stored, never a whole link or embed code typed by someone.
    trailer_youtube_id = models.CharField(
        max_length=11, blank=True, validators=[RegexValidator(r"^[A-Za-z0-9_-]{11}\Z", "Not a YouTube video id.")]
    )
    # Calculated from reviews (see reviews.py). Empty until the first review.
    audience_rating = models.DecimalField(max_digits=3, decimal_places=1, null=True, blank=True, editable=False)
    review_count = models.PositiveIntegerField(default=0, editable=False)

    class Meta:
        ordering = ["title"]

    def __str__(self):
        return self.title

    @property
    def display_rating(self):
        return self.rating if self.audience_rating is None else self.audience_rating

    @property
    def trailer_embed_url(self):
        if not YOUTUBE_ID.fullmatch(self.trailer_youtube_id or ""):
            return ""
        return f"https://www.youtube-nocookie.com/embed/{self.trailer_youtube_id}"


class CastMember(models.Model):
    name = models.CharField(max_length=150)
    photo_url = models.URLField(blank=True)
    tmdb_id = models.PositiveIntegerField(unique=True, null=True, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class MovieCast(models.Model):
    """Which person plays which character in which movie."""

    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="cast")
    member = models.ForeignKey(CastMember, on_delete=models.CASCADE, related_name="roles")
    character = models.CharField(max_length=200, blank=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "pk"]
        verbose_name = "cast role"
        constraints = [models.UniqueConstraint(fields=["movie", "member"], name="one_role_row_per_person")]

    def __str__(self):
        return f"{self.member} in {self.movie}"


class MoviePoster(models.Model):
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="posters")
    image_url = models.URLField("image link (https)", validators=[URLValidator(schemes=["https"])])
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "pk"]
        constraints = [models.UniqueConstraint(fields=["movie", "image_url"], name="no_duplicate_poster")]

    def __str__(self):
        return f"Poster of {self.movie}"


class Review(models.Model):
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="reviews")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reviews")
    score = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(10)])
    text = models.TextField(max_length=2000)
    is_hidden = models.BooleanField("hidden by admin", default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [models.UniqueConstraint(fields=["movie", "user"], name="one_review_per_user_movie")]
        indexes = [models.Index(fields=["movie", "is_hidden", "-created_at"], name="review_movie_time_idx")]

    def __str__(self):
        return f"{self.user} on {self.movie}: {self.score}/10"


class ReviewReport(models.Model):
    class Reason(models.TextChoices):
        SPAM = "spam", "Spam or advertising"
        ABUSE = "abuse", "Abusive or hateful"
        SPOILER = "spoiler", "Contains spoilers"
        OTHER = "other", "Something else"

    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name="reports")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="review_reports")
    reason = models.CharField(max_length=20, choices=Reason.choices)
    note = models.CharField("details (optional)", max_length=300, blank=True)
    resolved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["resolved", "-created_at"]
        constraints = [models.UniqueConstraint(fields=["review", "user"], name="one_report_per_user_review")]

    def __str__(self):
        return f"{self.get_reason_display()} - {self.review}"


# How long a show occupies its screen: the film plus time to clean and let people in.
DEFAULT_RUNTIME_MINUTES = 180  # used when the movie has no duration yet
CLEANING_MINUTES = 15


def show_length(movie):
    return timedelta(minutes=(movie.duration_minutes or DEFAULT_RUNTIME_MINUTES) + CLEANING_MINUTES)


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
            models.Index(fields=["start_time"], name="show_time_idx"),
        ]

    def __str__(self):
        return f"{self.movie} at {self.screen} ({self.start_time:%d %b %Y})"

    @property
    def end_time(self):
        return self.start_time + show_length(self.movie)

    def overlapping_shows(self):
        """Other shows on the same screen whose time overlaps this one."""
        if not (self.screen_id and self.movie_id and self.start_time):
            return []
        earlier = Show.objects.filter(
            screen_id=self.screen_id, start_time__lt=self.end_time, start_time__gt=self.start_time - timedelta(hours=12)
        ).select_related("movie").exclude(pk=self.pk)
        return [other for other in earlier if other.end_time > self.start_time]

    def clean(self):
        """Django Admin runs this: one screen cannot play two movies at the same time."""
        clash = self.overlapping_shows()
        if clash:
            other = clash[0]
            raise ValidationError(
                f"This screen is already used by {other.movie} from "
                f"{timezone.localtime(other.start_time):%d %b %H:%M} to {timezone.localtime(other.end_time):%H:%M}. "
                "Choose another time or screen."
            )


# payment_reference of generated test bookings (see seed_bulk_bookings).
BULK_PREFIX = "BULK-"


class Booking(models.Model):
    """One booking. Real payment is added in Task 4."""

    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        CANCELLED = "cancelled", "Cancelled"

    class EmailStatus(models.TextChoices):
        NOT_REQUIRED = "not_required", "Not required"
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bookings")
    show = models.ForeignKey(Show, on_delete=models.CASCADE, related_name="bookings")
    seat_count = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)])
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CONFIRMED)
    created_at = models.DateTimeField(auto_now_add=True)

    # Money. amount is fixed at booking time, so later price changes do not rewrite history.
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    refund_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    # Ticket details. null=True lets older rows exist before they are filled in.
    reference = models.CharField("booking ID", max_length=20, unique=True, null=True, editable=False)
    verification_token = models.CharField(max_length=64, unique=True, null=True, editable=False)
    payment_reference = models.CharField(max_length=100, blank=True)

    # Email delivery tracking.
    email = models.EmailField(blank=True)
    email_status = models.CharField(max_length=20, choices=EmailStatus.choices, default=EmailStatus.NOT_REQUIRED)
    email_attempts = models.PositiveSmallIntegerField(default=0)
    email_sent_at = models.DateTimeField(null=True, blank=True)
    email_error = models.CharField(max_length=300, blank=True)

    # Set when staff scan the ticket's QR code at the theater entrance.
    checked_in_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"], name="booking_user_time_idx"),
            models.Index(fields=["show", "status"], name="booking_show_status_idx"),
            # Dashboard: date ranges over all bookings and over cancellations.
            models.Index(fields=["created_at"], name="booking_time_idx"),
            models.Index(fields=["cancelled_at"], name="booking_cancelled_idx"),
        ]
        permissions = [("view_dashboard", "Can view the analytics dashboard")]

    def __str__(self):
        return f"Booking {self.reference} by {self.user}"

    @property
    def cancel_deadline(self):
        """The last moment a customer can cancel: CANCELLATION_CUTOFF_MINUTES before the show starts."""
        return self.show.start_time - timedelta(minutes=settings.CANCELLATION_CUTOFF_MINUTES)

    @property
    def can_cancel(self):
        return self.status == self.Status.CONFIRMED and timezone.now() < self.cancel_deadline

    def save(self, *args, **kwargs):
        if not self.reference:
            self.reference = "BK" + secrets.token_hex(5).upper()
        if not self.verification_token:
            self.verification_token = secrets.token_urlsafe(24)
        if self._state.adding and not self.amount:
            self.amount = self.show.price * self.seat_count
        if self.status == self.Status.CANCELLED and not self.cancelled_at:
            self.cancelled_at = timezone.now()
            self.refund_amount = self.amount  # test mode: a cancellation is refunded in full
        elif self.status == self.Status.CONFIRMED:
            self.cancelled_at, self.refund_amount = None, 0
        super().save(*args, **kwargs)
        if self.status == self.Status.CANCELLED:
            self.seats.all().delete()  # free the seats for other people


class BookedSeat(models.Model):
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="seats")
    show = models.ForeignKey(Show, on_delete=models.CASCADE, related_name="booked_seats")
    label = models.CharField(max_length=5)

    class Meta:
        ordering = ["label"]
        # The database itself refuses to sell one seat of a show twice.
        constraints = [models.UniqueConstraint(fields=["show", "label"], name="one_booking_per_seat")]

    def __str__(self):
        return self.label


class SeatHold(models.Model):
    """A seat kept for one user for a short time while they finish booking."""

    show = models.ForeignKey(Show, on_delete=models.CASCADE, related_name="holds")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="seat_holds")
    label = models.CharField(max_length=5)
    expires_at = models.DateTimeField()

    class Meta:
        ordering = ["label"]
        # The database itself refuses two holds on one seat of a show.
        constraints = [models.UniqueConstraint(fields=["show", "label"], name="one_hold_per_seat")]
        indexes = [models.Index(fields=["show", "expires_at"], name="hold_show_expiry_idx")]

    def __str__(self):
        return f"{self.label} held by {self.user}"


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


class Payment(models.Model):
    """One attempt to pay for held seats through Razorpay (test mode).

    A Booking is created only after the payment is verified on the server.
    """

    class Status(models.TextChoices):
        CREATED = "created", "Waiting for payment"
        PAID = "paid", "Paid"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"
        EXPIRED = "expired", "Expired"
        REFUNDED = "refunded", "Refunded"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="payments")
    show = models.ForeignKey(Show, on_delete=models.CASCADE, related_name="payments")
    seats = models.JSONField(default=list)  # e.g. ["A1", "A2"]
    email = models.EmailField(blank=True)  # where the ticket goes after payment
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default="inr")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CREATED, db_index=True)

    # Razorpay's IDs. unique=True means the database itself refuses a second row with the same ID.
    order_id = models.CharField("order ID", max_length=255, unique=True, null=True, blank=True)  # order_...
    transaction_id = models.CharField("transaction ID", max_length=255, unique=True, null=True, blank=True)  # pay_...

    # At most one booking per payment, so a repeated webhook cannot create a second one.
    booking = models.OneToOneField(
        Booking, on_delete=models.SET_NULL, null=True, blank=True, related_name="payment"
    )
    failure_reason = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    # The seats are kept for the user only until this moment (the 2-minute hold they chose them with).
    expires_at = models.DateTimeField(null=True, blank=True)
    # Razorpay's refund ID (rfnd_...), set when the money was really sent back.
    refund_id = models.CharField("refund ID", max_length=255, unique=True, null=True, blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # The database itself refuses a second unfinished payment for the same user and show.
            models.UniqueConstraint(
                fields=["user", "show"],
                condition=models.Q(status="created"),
                name="one_pending_payment_per_user_show",
            )
        ]

    def __str__(self):
        return f"Payment {self.pk} ({self.status}) - {self.amount} {self.currency.upper()}"

    @property
    def shown_transaction_id(self):
        """The paid transaction ID, or for a failed order the ID of its last attempt (pay_...)."""
        if self.transaction_id:
            return self.transaction_id
        attempts = list(self.attempts.all())
        return attempts[-1].gateway_payment_id if attempts else ""


class PaymentAttempt(models.Model):
    """One try at paying an order, as Razorpay reported it (pay_... ID).

    A Payment is the whole order. A customer can fail twice and then succeed, so the order
    needs one row per attempt to keep every transaction ID.
    """

    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name="attempts")
    gateway_payment_id = models.CharField("transaction ID", max_length=255, unique=True)
    status = models.CharField(max_length=30)  # as Razorpay says: failed, authorized, captured ...
    failure_reason = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self):
        return f"{self.gateway_payment_id} ({self.status})"
