# Movie Booking (Django)

## Task 1: Movie discovery
Title search; filters for genre, language, city, theater, release date, rating, show date and timing;
sorting by popularity, newest, rating and price; live match count; pagination; "Recommended for You".

## Task 2: Tickets and email
Seat booking (test mode, no real payment yet), PDF ticket with QR code, email through Celery with
automatic retries, "My bookings" page with ticket download, and a ticket verification page.

### Extra setup
1. Install a Redis server (on Windows, Memurai Developer Edition) so it listens on port 6379.
2. `copy .env.example .env` and, for real emails, fill in a Gmail address and app password.
3. Terminal 1: `python manage.py runserver`
4. Terminal 2: `celery -A config worker -l info --pool=solo`  (restart it after changing code or .env)

If Redis was down during a booking: `python manage.py resend_tickets`

### How it works
- The booking is saved first; the email is queued only after the save (`transaction.on_commit`).
- If the queue is unavailable the booking still succeeds and stays "Pending".
- A failed email is retried 5 times, waiting 30, 60, 120, 240 and 480 seconds, then marked "Failed".
- The database allows each seat of a show to be booked only once.
- The PDF is built when needed, so no ticket files are stored.
- The QR code opens a verification page. It uses SITE_URL, so a phone can only open it on a deployed site.

## Real movie data (TMDB)
1. Create a free account at themoviedb.org and request a developer API key (non-commercial use).
2. Put the "API Read Access Token" in `.env` as `TMDB_READ_TOKEN=`.
3. `python manage.py import_movies --hide-sample`

Movies and posters come from TMDB. Theaters, show timings and prices are sample data.
Sample movies are hidden, not deleted, so old bookings keep working.

This product uses the TMDB API but is not endorsed or certified by TMDB.

## Run on Windows (Command Prompt, inside this folder)
    py -m venv venv
    venv\Scripts\activate
    python -m pip install -r requirements.txt
    python manage.py migrate
    python manage.py seed_data
    python manage.py createsuperuser
    python manage.py runserver

Site: http://127.0.0.1:8000  |  Admin: http://127.0.0.1:8000/admin
`seed_data` prints the password of the `demo_viewer` account the first time.
Sample shows are in the next 30 days; `python manage.py seed_data --reset` recreates movie data.

## Run the tests
    python manage.py test

## Where things are
| File | Job |
|---|---|
| movies/models.py | Database tables and indexes |
| movies/forms.py | Filter form and input validation |
| movies/services.py | Search, filter, sort and recommendation queries |
| movies/views.py | Receives requests and returns pages |
| movies/static/movies/filters.js | Updates results without a full reload |
| movies/booking.py | Creating bookings, queueing email |
| movies/tickets.py | PDF and QR code |
| movies/tasks.py | Celery email task and retries |
| movies/tests.py, movies/test_tickets.py | Automated tests |

## How it works
- **Exists:** city, theater, date and timing must all match the same show, and no movie is listed twice.
- **Subquery:** lowest price and popularity are calculated by the database.
- **select_related / prefetch_related:** the number of queries does not grow with the number of movies.
- **Paginator:** only 8 movies are loaded per page, and `paginator.count` gives the match count.
- **Recommendations:** genre and language of booked movies score 3, of viewed movies 1.
  Booked movies are left out. Users with no history see popular movies.

## Current limits
- Payment is simulated (reference starts with TEST-) until Task 4.
- Seats are not held while choosing; the 2-minute hold comes in Task 5.
- Every screen has the same 40-seat layout.
- Uses SQLite for now.
- Title search uses `icontains`, which a normal index does not speed up.
- Rating is entered by the admin until reviews are added (Task 3).
- Recommendations rank at most 200 candidate movies.
