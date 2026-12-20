from django import forms
from django.contrib import admin, messages
from django.db.models import Count, Q

from .booking import queue_ticket_email
from .models import (
    BookedSeat, Booking, CastMember, City, Genre, Language, Movie, MovieCast, MoviePoster,
    MovieView, Payment, PaymentAttempt, Review, ReviewReport, SeatHold, Screen, Show, Theater,
)
from .reviews import update_rating
from .youtube import video_id

admin.site.register([Genre, Language, City, Screen])


class ScreenInline(admin.TabularInline):
    model = Screen
    extra = 0


@admin.register(CastMember)
class CastMemberAdmin(admin.ModelAdmin):
    list_display = ["name"]
    search_fields = ["name"]


class MovieCastInline(admin.TabularInline):
    model = MovieCast
    extra = 1
    autocomplete_fields = ["member"]


class MoviePosterInline(admin.TabularInline):
    model = MoviePoster
    extra = 1


class MovieAdminForm(forms.ModelForm):
    trailer = forms.CharField(
        label="YouTube trailer", required=False, max_length=200, help_text="Paste the YouTube link."
    )

    class Meta:
        model = Movie
        exclude = ["trailer_youtube_id"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.trailer_youtube_id:
            self.initial["trailer"] = f"https://www.youtube.com/watch?v={self.instance.trailer_youtube_id}"

    def clean_trailer(self):
        try:
            return video_id(self.cleaned_data["trailer"])
        except ValueError as error:
            raise forms.ValidationError(str(error))

    def save(self, commit=True):
        self.instance.trailer_youtube_id = self.cleaned_data.get("trailer", "")
        return super().save(commit)


@admin.register(Theater)
class TheaterAdmin(admin.ModelAdmin):
    list_display = ["name", "city"]
    list_filter = ["city"]
    list_select_related = ["city"]
    search_fields = ["name"]
    inlines = [ScreenInline]


@admin.register(Movie)
class MovieAdmin(admin.ModelAdmin):
    form = MovieAdminForm
    inlines = [MovieCastInline, MoviePosterInline]
    list_display = [
        "title", "language", "release_date", "certificate", "duration_minutes",
        "rating", "audience_rating", "review_count", "is_active",
    ]
    list_filter = ["is_active", "certificate", "language", "genres"]
    readonly_fields = ["audience_rating", "review_count"]
    search_fields = ["title"]
    filter_horizontal = ["genres"]
    list_select_related = ["language"]


@admin.register(Show)
class ShowAdmin(admin.ModelAdmin):
    list_display = ["movie", "screen", "start_time", "price"]
    list_select_related = ["movie", "screen__theater__city"]
    autocomplete_fields = ["movie"]
    list_filter = ["screen__theater__city", "screen__theater"]
    search_fields = ["movie__title"]
    date_hierarchy = "start_time"


class BookedSeatInline(admin.TabularInline):
    model = BookedSeat
    extra = 0
    can_delete = False
    readonly_fields = ["show", "label"]

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ["reference", "user", "show", "seat_count", "amount", "status", "email_status", "created_at"]
    show_full_result_count = False  # skips a second full count on a large table
    list_filter = ["status", "email_status"]
    search_fields = ["reference", "payment_reference", "user__username"]
    list_select_related = ["user", "show__movie", "show__screen__theater__city"]
    raw_id_fields = ["show"]
    readonly_fields = ["status", "reference", "amount", "cancelled_at", "refund_amount", "email_attempts", "email_sent_at", "email_error"]
    inlines = [BookedSeatInline]
    actions = ["resend_ticket", "cancel_and_refund"]

    def has_add_permission(self, request):
        return False  # bookings are made on the website, which checks the seats

    @admin.action(permissions=["change"], description="Cancel and refund (Razorpay test mode)")
    def cancel_and_refund(self, request, queryset):
        """Cancels the booking and sends the money back through Razorpay.

        If Razorpay refuses or cannot be reached, that booking is NOT cancelled, so a refund is
        never written in our database unless the money really went back.
        """
        from . import razorpay_gateway as gateway
        from .payments import cancel_booking

        done = refunded = 0
        for booking_id in list(queryset.filter(status=Booking.Status.CONFIRMED).values_list("pk", flat=True)):
            try:
                booking, refund_id = cancel_booking(booking_id, gateway.refund_payment)
            except (gateway.GatewayError, gateway.PaymentConfigError) as error:
                self.message_user(request, f"Booking {booking_id} was NOT cancelled: {error}", level=messages.ERROR)
                continue
            done += 1
            refunded += bool(refund_id)
            if refund_id:
                self.message_user(request, f"Booking {booking.reference}: Razorpay refund {refund_id}.")
        self.message_user(
            request,
            f"Cancelled {done} booking(s). {refunded} refunded through Razorpay; "
            f"{done - refunded} had no Razorpay payment, so only the database was updated.",
        )

    @admin.action(permissions=["change"], description="Resend ticket email")
    def resend_ticket(self, request, queryset):
        ready = queryset.filter(status=Booking.Status.CONFIRMED, seats__isnull=False).exclude(email="").distinct()
        ids = list(ready.values_list("pk", flat=True))
        Booking.objects.filter(pk__in=ids).update(email_status=Booking.EmailStatus.PENDING)
        queued = sum(queue_ticket_email(pk) for pk in ids)
        self.message_user(request, f"Queued {queued} of {len(ids)} ticket email(s).")


@admin.register(SeatHold)
class SeatHoldAdmin(admin.ModelAdmin):
    list_display = ["label", "show", "user", "expires_at"]
    list_select_related = ["user", "show__movie", "show__screen__theater__city"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(MovieView)
class MovieViewAdmin(admin.ModelAdmin):
    list_display = ["user", "movie", "viewed_at"]
    list_select_related = ["user", "movie"]


def set_hidden(reviews, hidden):
    movie_ids = set(reviews.values_list("movie_id", flat=True))
    reviews.update(is_hidden=hidden)
    for movie_id in movie_ids:  # update() sends no signals, so recalculate here
        update_rating(movie_id)


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ["movie", "user", "score", "open_reports", "is_hidden", "created_at"]
    list_filter = ["is_hidden", "score"]
    search_fields = ["movie__title", "user__username", "text"]
    list_select_related = ["movie", "user"]
    readonly_fields = ["movie", "user", "created_at", "updated_at"]
    actions = ["hide", "unhide"]

    def has_add_permission(self, request):
        return False  # reviews come only from people who watched the movie

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            report_total=Count("reports", filter=Q(reports__resolved=False))
        )

    @admin.display(description="Open reports", ordering="report_total")
    def open_reports(self, review):
        return review.report_total

    @admin.action(permissions=["change"], description="Hide selected reviews")
    def hide(self, request, queryset):
        set_hidden(Review.objects.filter(pk__in=[r.pk for r in queryset]), True)

    @admin.action(permissions=["change"], description="Show selected reviews again")
    def unhide(self, request, queryset):
        set_hidden(Review.objects.filter(pk__in=[r.pk for r in queryset]), False)


@admin.register(ReviewReport)
class ReviewReportAdmin(admin.ModelAdmin):
    list_display = ["review", "reason", "user", "note", "resolved", "created_at"]
    list_filter = ["resolved", "reason"]
    list_select_related = ["review__movie", "review__user", "user"]
    readonly_fields = ["review", "user", "reason", "note", "created_at"]
    actions = ["hide_review", "dismiss"]

    def has_add_permission(self, request):
        return False

    @admin.action(permissions=["change"], description="Hide the reported review")
    def hide_review(self, request, queryset):
        ids = list(queryset.values_list("review_id", flat=True))
        set_hidden(Review.objects.filter(pk__in=ids), True)
        ReviewReport.objects.filter(review_id__in=ids).update(resolved=True)

    @admin.action(permissions=["change"], description="Dismiss: the review is fine")
    def dismiss(self, request, queryset):
        queryset.update(resolved=True)


class PaymentAttemptInline(admin.TabularInline):
    """Every Razorpay attempt of an order, failed ones included. Read-only."""

    model = PaymentAttempt
    extra = 0
    can_delete = False
    fields = ["gateway_payment_id", "status", "failure_reason", "created_at"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    """A read-only record of every payment attempt. Money history must not be edited by hand."""

    list_display = ["pk", "user", "show", "amount", "currency", "status", "shown_transaction_id", "refund_id", "created_at"]
    list_filter = ["status", "currency"]
    search_fields = ["order_id", "transaction_id", "user__username", "email"]
    list_select_related = ["user", "show__screen__theater__city", "show__movie"]
    show_full_result_count = False
    inlines = [PaymentAttemptInline]

    @admin.display(description="Transaction ID")
    def shown_transaction_id(self, payment):
        return payment.shown_transaction_id or "-"

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("attempts")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False  # money history is never deleted by hand
