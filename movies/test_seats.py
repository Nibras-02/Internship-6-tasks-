"""Task 5 tests: seat holds, expiry, changes, indicators and concurrency."""
import threading
from datetime import timedelta
from unittest import mock, skipUnless

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from .booking import confirm_hold, create_booking
from .models import BookedSeat, Booking, City, Language, Movie, Screen, SeatHold, Show, Theater
from .seats import BookingError, current_hold, hold_seats, release_seats, seat_states

QUEUE = "movies.tasks.send_ticket_email.apply_async"


def make_show():
    movie = Movie.objects.create(
        title="Seats", language=Language.objects.create(name="English"), release_date=timezone.localdate()
    )
    theater = Theater.objects.create(name="Harbour", city=City.objects.create(name="Kochi"))
    screen = Screen.objects.create(theater=theater, name="Screen 1")
    return Show.objects.create(movie=movie, screen=screen, start_time=timezone.now() + timedelta(days=1), price=150)


def expire(user):
    SeatHold.objects.filter(user=user).update(expires_at=timezone.now() - timedelta(seconds=1))


class HoldTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.show = make_show()
        cls.asha = User.objects.create_user("asha", email="asha@example.com")
        cls.ben = User.objects.create_user("ben", email="ben@example.com")

    def labels(self, user):
        return current_hold(user, self.show)[0]

    def test_hold_lasts_two_minutes(self):
        before = timezone.now()
        expires = hold_seats(self.asha, self.show, ["A1", "A2"])
        self.assertAlmostEqual((expires - before).total_seconds(), 120, delta=3)
        self.assertEqual(self.labels(self.asha), ["A1", "A2"])

    def test_held_seat_is_blocked_for_others_and_all_or_nothing(self):
        hold_seats(self.asha, self.show, ["A1"])
        hold_seats(self.ben, self.show, ["B1"])
        with self.assertRaises(BookingError):
            hold_seats(self.ben, self.show, ["A1", "B2"])
        self.assertEqual(self.labels(self.ben), ["B1"])  # old hold untouched
        with self.assertRaises(BookingError):
            create_booking(self.ben, self.show, ["A1"], "ben@example.com")

    def test_expired_hold_is_released_automatically(self):
        hold_seats(self.asha, self.show, ["A1"])
        expire(self.asha)
        self.assertEqual(seat_states(self.ben, self.show)["reserved"], [])
        hold_seats(self.ben, self.show, ["A1"])
        self.assertEqual(self.labels(self.ben), ["A1"])
        self.assertEqual(self.labels(self.asha), [])
        self.assertEqual(SeatHold.objects.count(), 1)  # the old row is gone

    def test_changing_seats_keeps_the_deadline(self):
        first = hold_seats(self.asha, self.show, ["A1", "A2"])
        second = hold_seats(self.asha, self.show, ["A2", "C3"])
        self.assertEqual(first, second)
        self.assertEqual(self.labels(self.asha), ["A2", "C3"])
        hold_seats(self.ben, self.show, ["A1"])  # given back

    def test_release(self):
        hold_seats(self.asha, self.show, ["A1"])
        release_seats(self.asha, self.show)
        self.assertEqual(seat_states(self.ben, self.show)["available"], 40)

    def test_confirm_books_once_only(self):
        hold_seats(self.asha, self.show, ["A1", "A2"])
        with mock.patch(QUEUE):
            booking = confirm_hold(self.asha, self.show, "asha@example.com")
        self.assertEqual(booking.seat_count, 2)
        self.assertFalse(SeatHold.objects.exists())
        with self.assertRaises(BookingError):  # a double click
            confirm_hold(self.asha, self.show, "asha@example.com")
        self.assertEqual(Booking.objects.count(), 1)
        with self.assertRaises(BookingError):
            hold_seats(self.ben, self.show, ["A1"])

    def test_cannot_confirm_after_expiry(self):
        hold_seats(self.asha, self.show, ["A1"])
        expire(self.asha)
        with self.assertRaises(BookingError):
            confirm_hold(self.asha, self.show, "asha@example.com")
        self.assertFalse(Booking.objects.exists())

    def test_limits(self):
        for seats in ([], ["Z9"], [f"A{n}" for n in range(1, 9)] + ["B1"]):
            with self.assertRaises(BookingError):
                hold_seats(self.asha, self.show, seats)

    def test_states_for_the_seat_map(self):
        create_booking(self.asha, self.show, ["E8"], "asha@example.com")
        hold_seats(self.asha, self.show, ["A1"])
        hold_seats(self.ben, self.show, ["B1"])
        state = seat_states(self.ben, self.show)
        self.assertEqual((state["booked"], state["reserved"], state["mine"]), (["E8"], ["A1"], ["B1"]))
        self.assertEqual(state["available"], 37)

    def test_pages(self):
        seats = reverse("book_show", args=[self.show.pk])
        status = reverse("seat_status", args=[self.show.pk])
        checkout = reverse("checkout", args=[self.show.pk])
        release = reverse("release_hold", args=[self.show.pk])
        self.assertEqual(self.client.get(status).status_code, 302)  # login needed
        hold_seats(self.asha, self.show, ["A1"])
        self.client.force_login(self.ben)

        self.assertContains(self.client.get(seats), "seat reserved")
        response = self.client.get(status)
        self.assertEqual(response.json()["reserved"], ["A1"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("asha", response.content.decode())
        self.assertContains(self.client.post(seats, {"seats": ["A1"]}), "just taken")
        self.assertRedirects(self.client.get(checkout), seats)  # nothing held

        self.assertRedirects(self.client.post(seats, {"seats": ["C1", "C2"]}), checkout)
        page = self.client.get(checkout)
        self.assertContains(page, "C1, C2")
        self.assertContains(page, "300")
        self.assertContains(page, 'data-seconds="1')
        self.assertContains(self.client.get(seats), "Update seats")

        self.assertEqual(self.client.get(release).status_code, 405)
        self.client.post(release)
        self.assertEqual(self.labels(self.ben), [])

        self.client.post(seats, {"seats": ["C1"]})
        expire(self.ben)
        response = self.client.post(checkout, {"email": "ben@example.com"}, follow=True)
        self.assertContains(response, "hold has ended")
        self.assertFalse(Booking.objects.exists())


@skipUnless(connection.vendor == "postgresql", "real parallel requests need PostgreSQL")
class ConcurrencyTests(TransactionTestCase):
    def race(self, action, count=20):
        results, barrier = [], threading.Barrier(count)

        def run(number):
            try:
                barrier.wait()
                action(number)
                results.append("won")
            except BookingError:
                results.append("lost")
            except Exception as error:  # anything else is a bug
                results.append(repr(error))
            finally:
                connection.close()

        threads = [threading.Thread(target=run, args=[n]) for n in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return sorted(results)

    def setUp(self):
        self.show = make_show()
        self.users = [User.objects.create_user(f"user{n}") for n in range(20)]

    def test_twenty_people_want_one_seat(self):
        results = self.race(lambda n: hold_seats(self.users[n], self.show, ["A1"]))
        self.assertEqual(results, ["lost"] * 19 + ["won"])
        self.assertEqual(SeatHold.objects.count(), 1)

    def test_twenty_bookings_of_overlapping_seats(self):
        with mock.patch(QUEUE):
            results = self.race(
                lambda n: create_booking(self.users[n], self.show, ["B1", f"C{n % 8 + 1}"], "x@example.com")
            )
        self.assertEqual(results, ["lost"] * 19 + ["won"])
        self.assertEqual((Booking.objects.count(), BookedSeat.objects.count()), (1, 2))

    def test_double_click_on_confirm(self):
        hold_seats(self.users[0], self.show, ["D1"])
        with mock.patch(QUEUE):
            results = self.race(lambda n: confirm_hold(self.users[0], self.show, "x@example.com"), count=5)
        self.assertEqual(results, ["lost"] * 4 + ["won"])
        self.assertEqual(Booking.objects.count(), 1)
