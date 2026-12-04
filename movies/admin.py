from django.contrib import admin

from .booking import queue_ticket_email
from .models import BookedSeat, Booking, City, Genre, Language, Movie, MovieView, Screen, Show, Theater

admin.site.register([Genre, Language, City, Screen])


@admin.register(Theater)
class TheaterAdmin(admin.ModelAdmin):
    list_display = ["name", "city"]
    list_filter = ["city"]
    list_select_related = ["city"]


@admin.register(Movie)
class MovieAdmin(admin.ModelAdmin):
    list_display = ["title", "language", "release_date", "rating", "is_active"]
    list_filter = ["is_active", "language", "genres"]
    search_fields = ["title"]
    filter_horizontal = ["genres"]
    list_select_related = ["language"]


@admin.register(Show)
class ShowAdmin(admin.ModelAdmin):
    list_display = ["movie", "screen", "start_time", "price"]
    list_select_related = ["movie", "screen__theater__city"]
    autocomplete_fields = ["movie"]


class BookedSeatInline(admin.TabularInline):
    model = BookedSeat
    extra = 0
    can_delete = False
    readonly_fields = ["show", "label"]

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ["reference", "user", "show", "seat_count", "status", "email_status", "created_at"]
    list_filter = ["status", "email_status"]
    search_fields = ["reference", "payment_reference", "user__username"]
    list_select_related = ["user", "show__movie", "show__screen__theater__city"]
    raw_id_fields = ["show"]
    readonly_fields = ["reference", "email_attempts", "email_sent_at", "email_error"]
    inlines = [BookedSeatInline]
    actions = ["resend_ticket"]

    @admin.action(description="Resend ticket email")
    def resend_ticket(self, request, queryset):
        ready = queryset.filter(status=Booking.Status.CONFIRMED, seats__isnull=False).exclude(email="").distinct()
        ids = list(ready.values_list("pk", flat=True))
        Booking.objects.filter(pk__in=ids).update(email_status=Booking.EmailStatus.PENDING)
        queued = sum(queue_ticket_email(pk) for pk in ids)
        self.message_user(request, f"Queued {queued} of {len(ids)} ticket email(s).")


@admin.register(MovieView)
class MovieViewAdmin(admin.ModelAdmin):
    list_display = ["user", "movie", "viewed_at"]
    list_select_related = ["user", "movie"]
