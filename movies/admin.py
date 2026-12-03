from django.contrib import admin

from .models import Booking, City, Genre, Language, Movie, MovieView, Screen, Show, Theater

admin.site.register([Genre, Language, City, Screen])


@admin.register(Theater)
class TheaterAdmin(admin.ModelAdmin):
    list_display = ["name", "city"]
    list_filter = ["city"]
    list_select_related = ["city"]


@admin.register(Movie)
class MovieAdmin(admin.ModelAdmin):
    list_display = ["title", "language", "release_date", "rating"]
    list_filter = ["language", "genres"]
    search_fields = ["title"]
    filter_horizontal = ["genres"]
    list_select_related = ["language"]


@admin.register(Show)
class ShowAdmin(admin.ModelAdmin):
    list_display = ["movie", "screen", "start_time", "price"]
    list_select_related = ["movie", "screen__theater__city"]
    autocomplete_fields = ["movie"]


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ["pk", "user", "show", "seat_count", "status", "created_at"]
    list_filter = ["status"]
    list_select_related = ["user", "show__movie", "show__screen__theater__city"]
    raw_id_fields = ["show"]


@admin.register(MovieView)
class MovieViewAdmin(admin.ModelAdmin):
    list_display = ["user", "movie", "viewed_at"]
    list_select_related = ["user", "movie"]
