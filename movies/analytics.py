"""Dashboard numbers. Every figure is calculated by the database (ORM aggregation),
so Python never loops over individual bookings."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, time, timedelta

from django.contrib.auth.models import User
from django.db.models import Count, DateField, Q, Sum
from django.db.models.functions import ExtractHour, Trunc
from django.utils import timezone

from .models import BULK_PREFIX, Booking, Show
from .seats import VALID_SEATS

PERIODS = [("day", "Daily"), ("week", "Weekly"), ("month", "Monthly"), ("year", "Yearly")]
CAPACITY = len(VALID_SEATS)  # seats per screen


# "Real bookings only" hides the generated test data (payment reference BULK-..., users bulk_user_N),
# so money figures can be read without it. Set once per request with `with data_scope(real=True):`.
_real_only = ContextVar("real_only", default=False)
BULK_USER_PREFIX = "bulk_user_"


@contextmanager
def data_scope(real):
    token = _real_only.set(bool(real))
    try:
        yield
    finally:
        _real_only.reset(token)


def scoped(bookings):
    if _real_only.get():
        return bookings.exclude(payment_reference__startswith=BULK_PREFIX)
    return bookings


def midnight(date):
    return timezone.make_aware(datetime.combine(date, time.min))


def between(field, start, end):
    """start and end are dates, both included. A plain range keeps the index usable."""
    return {f"{field}__gte": midnight(start), f"{field}__lt": midnight(end + timedelta(days=1))}


def confirmed(start, end):
    return scoped(Booking.objects.filter(status=Booking.Status.CONFIRMED, **between("created_at", start, end)))


def cancelled(start, end):
    return scoped(Booking.objects.filter(status=Booking.Status.CANCELLED, **between("cancelled_at", start, end)))


def period_of(field, period):
    return Trunc(field, period, output_field=DateField())


def current_revenue():
    """Revenue today, this week, this month and this year, in one query."""
    today = timezone.localdate()
    starts = {
        "today": today,
        "week": today - timedelta(days=today.weekday()),
        "month": today.replace(day=1),
        "year": today.replace(month=1, day=1),
    }
    totals = confirmed(min(starts.values()), today).aggregate(
        **{name: Sum("amount", filter=Q(created_at__gte=midnight(day)), default=0) for name, day in starts.items()}
    )
    return totals


def real_users():
    users = User.objects.all()
    return users.exclude(username__startswith=BULK_USER_PREFIX) if _real_only.get() else users


def summary(start, end):
    data = confirmed(start, end).aggregate(
        revenue=Sum("amount", default=0), bookings=Count("id"), tickets=Sum("seat_count", default=0)
    )
    data.update(cancelled(start, end).aggregate(cancellations=Count("id"), refunds=Sum("refund_amount", default=0)))
    data["new_users"] = real_users().filter(**between("date_joined", start, end)).count()
    return data


def trend(start, end, period):
    return list(
        confirmed(start, end)
        .annotate(period=period_of("created_at", period))
        .values("period")
        .annotate(revenue=Sum("amount"), bookings=Count("id"), tickets=Sum("seat_count"))
        .order_by("period")
    )


def cancellation_trend(start, end, period):
    return list(
        cancelled(start, end)
        .annotate(period=period_of("cancelled_at", period))
        .values("period")
        .annotate(cancellations=Count("id"), refunds=Sum("refund_amount"))
        .order_by("period")
    )


def top_movies(start, end, limit=10):
    return list(
        confirmed(start, end)
        .values("show__movie_id", "show__movie__title")
        .annotate(bookings=Count("id"), revenue=Sum("amount"), tickets=Sum("seat_count"))
        .order_by("-bookings", "-tickets", "show__movie_id")[:limit]  # most booked first
    )


def top_theaters(start, end, limit=10):
    return list(
        confirmed(start, end)
        .values("show__screen__theater_id", "show__screen__theater__name", "show__screen__theater__city__name")
        .annotate(revenue=Sum("amount"), tickets=Sum("seat_count"))
        .order_by("-revenue", "show__screen__theater_id")[:limit]
    )


def occupancy(start, end):
    """Seats sold / seats offered, per theater, for shows that play in the range.

    Two separate grouped queries: joining shows to bookings while counting shows
    would count a show once for every booking it has.
    """
    key = "screen__theater_id"
    offered = Show.objects.filter(**between("start_time", start, end))
    if _real_only.get():
        # Generated shows only ever hold generated bookings, so "real only" must not count their seats as offered.
        offered = offered.exclude(bookings__payment_reference__startswith=BULK_PREFIX)
    shows = (
        offered
        .values(key, "screen__theater__name", "screen__theater__city__name")
        .annotate(shows=Count("id"))
        .order_by()
    )
    sold = dict(
        scoped(Booking.objects.filter(status=Booking.Status.CONFIRMED, **between("show__start_time", start, end)))
        .values_list("show__screen__theater_id")
        .annotate(tickets=Sum("seat_count"))
        .order_by()
    )
    rows = [
        {
            "theater": row["screen__theater__name"],
            "city": row["screen__theater__city__name"],
            "shows": row["shows"],
            "sold": sold.get(row[key], 0),
            "seats": row["shows"] * CAPACITY,
            "percent": round(100 * sold.get(row[key], 0) / (row["shows"] * CAPACITY), 1),
        }
        for row in shows
    ]
    return sorted(rows, key=lambda r: (-r["percent"], r["theater"]))


def peak_hours(start, end):
    """At which hour of the day people book (India time)."""
    counts = dict(
        confirmed(start, end)
        .annotate(hour=ExtractHour("created_at"))
        .values_list("hour")
        .annotate(bookings=Count("id"))
        .order_by()
    )
    return [{"hour": f"{hour:02d}:00", "bookings": counts.get(hour, 0)} for hour in range(24)]


def user_growth(start, end, period):
    total = real_users().filter(date_joined__lt=midnight(start)).count()
    rows = list(
        real_users().filter(**between("date_joined", start, end))
        .annotate(period=period_of("date_joined", period))
        .values("period")
        .annotate(new_users=Count("id"))
        .order_by("period")
    )
    for row in rows:
        total += row["new_users"]
        row["total_users"] = total
    return rows


def with_bars(rows, field):
    """Add a 0-100 width to each row for the simple CSS bar chart."""
    biggest = max((row[field] for row in rows), default=0)
    for row in rows:
        row["bar"] = round(100 * float(row[field]) / float(biggest)) if biggest else 0
    return rows
