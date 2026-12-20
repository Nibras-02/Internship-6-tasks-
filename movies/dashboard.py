"""Admin analytics dashboard and CSV export."""
import csv
from datetime import timedelta

from django import forms
from django.contrib.auth.decorators import login_required, permission_required
from django.http import HttpResponseBadRequest, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import analytics
from .forms import DateInput
from .models import Booking

MAX_DAYS = 3 * 366


class RangeForm(forms.Form):
    start = forms.DateField(label="From", widget=DateInput)
    end = forms.DateField(label="To", widget=DateInput)
    period = forms.ChoiceField(label="Group by", choices=analytics.PERIODS)
    data = forms.ChoiceField(
        label="Data", required=False,
        choices=[("all", "All bookings (includes generated test data)"), ("real", "Real bookings only")],
    )

    def clean(self):
        data = super().clean()
        start, end = data.get("start"), data.get("end")
        if start and end:
            if start > end:
                raise forms.ValidationError("The 'From' date must be before the 'To' date.")
            if (end - start).days > MAX_DAYS:
                raise forms.ValidationError("Choose a range of at most three years.")
            if start.year < 2000 or end.year > 2100:
                raise forms.ValidationError("Choose dates between 2000 and 2100.")
        return data


def range_form(request):
    today = timezone.localdate()
    initial = {"start": today - timedelta(days=29), "end": today, "period": "day", "data": "all"}
    data = {name: request.GET.get(name) or value for name, value in initial.items()}
    return RangeForm(data)


def dashboard_access(view):
    """Logged out: go to login. Logged in without the permission: 403 Forbidden."""
    return never_cache(login_required(permission_required("movies.view_dashboard", raise_exception=True)(view)))


@dashboard_access
def dashboard(request):
    form = range_form(request)
    context = {"form": form, "query": request.GET.urlencode(), "reports": [
        ("bookings", "All bookings"), ("revenue", "Revenue"), ("movies", "Movies"), ("theaters", "Theaters"),
        ("occupancy", "Occupancy"), ("hours", "Peak hours"), ("cancellations", "Cancellations"), ("users", "Users"),
    ]}
    if form.is_valid():
        start, end, period = (form.cleaned_data[k] for k in ("start", "end", "period"))
        with analytics.data_scope(form.cleaned_data["data"] == "real"):
            context.update(
                now=timezone.now(),
                current=analytics.current_revenue(),
                summary=analytics.summary(start, end),
                trend=analytics.with_bars(analytics.trend(start, end, period), "revenue"),
                cancellations=analytics.cancellation_trend(start, end, period),
                movies=analytics.with_bars(analytics.top_movies(start, end), "bookings"),
                theaters=analytics.with_bars(analytics.top_theaters(start, end), "revenue"),
                occupancy=analytics.occupancy(start, end),
                hours=analytics.with_bars(analytics.peak_hours(start, end), "bookings"),
                growth=analytics.user_growth(start, end, period),
            )
    # The page asks for just the numbers every 15 seconds.
    partial = request.headers.get("x-requested-with") == "fetch"
    template = "movies/partials/dashboard.html" if partial else "movies/dashboard.html"
    return render(request, template, context)


# ---- CSV export -----------------------------------------------------------

def booking_rows(start, end, period):
    fields = [
        "reference", "created_at", "status", "user__username", "show__movie__title",
        "show__screen__theater__name", "show__start_time", "seat_count", "amount",
        "cancelled_at", "refund_amount",
    ]
    yield [
        "Booking ID", "Booked at", "Status", "User", "Movie", "Theater", "Show time",
        "Seats", "Amount", "Cancelled at", "Refund",
    ]
    rows = analytics.scoped(Booking.objects.filter(**analytics.between("created_at", start, end)))
    # Keyset paging: each query asks for "the next 2000 rows after the last id". It never needs a
    # database cursor, so memory stays small even when the database connection pool (Neon, pgbouncer)
    # would buffer a whole streamed result.
    last_id = 0
    while True:
        chunk = list(rows.filter(pk__gt=last_id).order_by("pk").values_list("pk", *fields)[:2000])
        if not chunk:
            break
        last_id = chunk[-1][0]
        for row in chunk:
            yield [timezone.localtime(v).strftime("%Y-%m-%d %H:%M") if hasattr(v, "tzinfo") else v for v in row[1:]]


def table(header, keys, rows):
    yield header
    for row in rows:
        yield [row[key] for key in keys]


REPORTS = {
    "bookings": booking_rows,
    "revenue": lambda s, e, p: table(
        ["Period", "Revenue", "Bookings", "Tickets"], ["period", "revenue", "bookings", "tickets"],
        analytics.trend(s, e, p)),
    "cancellations": lambda s, e, p: table(
        ["Period", "Cancellations", "Refunds"], ["period", "cancellations", "refunds"],
        analytics.cancellation_trend(s, e, p)),
    "movies": lambda s, e, p: table(
        ["Movie", "Bookings", "Tickets", "Revenue"], ["show__movie__title", "bookings", "tickets", "revenue"],
        analytics.top_movies(s, e, limit=1000)),
    "theaters": lambda s, e, p: table(
        ["Theater", "City", "Revenue", "Tickets"],
        ["show__screen__theater__name", "show__screen__theater__city__name", "revenue", "tickets"],
        analytics.top_theaters(s, e, limit=1000)),
    "occupancy": lambda s, e, p: table(
        ["Theater", "City", "Shows", "Seats sold", "Seats offered", "Occupancy %"],
        ["theater", "city", "shows", "sold", "seats", "percent"], analytics.occupancy(s, e)),
    "hours": lambda s, e, p: table(["Hour", "Bookings"], ["hour", "bookings"], analytics.peak_hours(s, e)),
    "users": lambda s, e, p: table(
        ["Period", "New users", "Total users"], ["period", "new_users", "total_users"],
        analytics.user_growth(s, e, p)),
}


def safe_cell(value):
    """Stop a spreadsheet from running a title or username as a formula."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return "" if value is None else value


class Echo:
    def write(self, value):
        return value


@dashboard_access
def export_csv(request):
    form = range_form(request)
    report = REPORTS.get(request.GET.get("report", "bookings"))
    if report is None or not form.is_valid():
        return HttpResponseBadRequest("Unknown report or invalid dates.")
    start, end, period = (form.cleaned_data[k] for k in ("start", "end", "period"))
    real = form.cleaned_data["data"] == "real"
    writer = csv.writer(Echo())

    def lines():
        with analytics.data_scope(real):
            for row in report(start, end, period):
                yield writer.writerow([safe_cell(v) for v in row])

    response = StreamingHttpResponse(lines(), content_type="text/csv; charset=utf-8")
    name = request.GET.get("report", "bookings")
    response["Content-Disposition"] = f'attachment; filename="{name}-{start}-to-{end}.csv"'
    return response
