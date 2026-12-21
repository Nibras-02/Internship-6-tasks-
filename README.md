# Movie Booking (Django)

## Design

The site is called **CineVerse** (change `SITE_NAME` in `config/settings.py`).
It has a dark and a light theme (button in the top bar, remembered in the browser) and works on phones.
Banner pictures come from TMDB: `python manage.py add_backdrops` adds them to movies imported earlier.

## Task 1: Movie discovery
Title search; filters for genre, language, city, theater, release date, rating, show date and timing;
sorting by popularity, newest, rating and price; live match count; pagination; "Recommended for You".

## Task 2: Tickets and email
Seat booking (paid with Razorpay in test mode, see README_TASK4.md), branded PDF ticket with QR code, email through Celery with
automatic retries, "My bookings" page with ticket download, and a ticket verification page.

### Extra setup
1. Install a Redis server (on Windows, Memurai Developer Edition) so it listens on port 6379.
2. `copy .env.example .env` and, for real emails, fill in a Gmail address and app password.
3. Terminal 1: `python manage.py runserver`
4. Terminal 2: `celery -A config worker -l info --pool=solo`  (restart it after changing code or .env)

If Redis was down during a booking, nothing is lost: the email stays "Pending" and is queued again
automatically (when the bookings or profile page opens, and every 5 minutes if the worker runs with `-B`:
`celery -A config worker -B -l info --pool=solo`). To do it by hand: `python manage.py resend_tickets`.
Staff can scan a ticket's QR code and press **Mark as entered** (needs the "change booking" permission); a ticket works once.

### How it works
- The booking is saved first; the email is queued only after the save (`transaction.on_commit`).
- If the queue is unavailable the booking still succeeds and stays "Pending".
- A failed email is retried 5 times, waiting 30, 60, 120, 240 and 480 seconds, then marked "Failed".
- The database allows each seat of a show to be booked only once.

## Seat selection and holds (Task 5)

- Choose up to 8 seats, then they are held for 2 minutes from that moment. Paying does **not** extend the hold: finish paying before it ends or the seats are released. Choosing other seats in another tab closes the waiting payment.
- The seat map shows Available, Your selection, Reserved and Booked, and refreshes every 3 seconds
  (polling, because the site runs on serverless functions without long-lived connections).
- Every seat change runs in `transaction.atomic()` after locking the show row (`select_for_update`),
  and unique constraints on (show, seat) back this up.
- An expired hold counts as free immediately; its row is deleted at the next seat change for that show.
- Parallel-request tests run only on PostgreSQL (`DATABASE_URL`), as used on the live site.
- The PDF is built when needed, so no ticket files are stored.
- The QR code opens a verification page. It uses SITE_URL, so a phone can only open it on a deployed site.

## Task 6: Admin analytics dashboard

Open `/dashboard/` as a superuser (or a user given the permission **Can view the analytics dashboard**).
Visitors are sent to the login page; other users get "403 Forbidden".

- Revenue today / this week / month / year, and a daily, weekly, monthly or yearly trend
- Bookings, tickets, peak booking hours, top movies and theaters, seat occupancy per theater
- Cancellations, refunds and user growth
- Date range filter, CSV downloads, and numbers that refresh every 15 seconds

To cancel a booking: Django admin > Bookings > tick it > **Cancel and refund (Razorpay test mode)**. The money goes back through Razorpay's refund API (test money only); if Razorpay refuses, the booking stays confirmed.
The dashboard has a **Data** filter: "Real bookings only" hides the generated `BULK-` test data.

Test data (all marked `BULK-`, in the past, and ignored by movie popularity):

    python manage.py seed_bulk_bookings --count 120000
    python manage.py seed_bulk_bookings --delete

On the live site, set the environment variable `BULK_BOOKINGS` to `100000` (or `delete`) and redeploy.
Speed measurements are in [PERFORMANCE.md](PERFORMANCE.md).

## Task 3: Movie management, reviews and recommendations
- Admin (`/admin`): movies, genres, languages, cast members, theaters, screens and show schedules.
  A screen cannot have two shows at overlapping times (film length + 15 minutes); the admin form refuses them.
- Movie page: YouTube trailer, several posters, cast, age certificate, duration and description.
- Reviews (1-10): only after a confirmed booking whose show has finished; editable; average rating
  updates automatically; "Verified viewer" badge; other users can report a review.
- Moderation: Admin > Review reports > "Hide the reported review".
- Similar movies (genre and language), "Trending now" and "Recently released".

### Setup after pulling this version
    python manage.py migrate
    python manage.py import_movies      (adds trailers, cast, certificates and posters)

### Testing reviews without waiting for a show to finish
    python manage.py demo_watched YOUR_USERNAME "Movie title"
This creates clearly marked test data (payment reference `DEMO-WATCHED`).

### Security and design notes
- Only the 11-character YouTube video id is stored. Other websites and pasted embed code are rejected.
- The trailer uses youtube-nocookie.com inside a sandboxed iframe.
- Review permission is checked on the server, not only by hiding the link.
- The database allows one review per user per movie, and one report per user per review.
- Rating filter and sort use the review average, or the TMDB rating when there are no reviews.
- Trending: last 7 days, booked seat 3 points, review 2, page view 1; TMDB popularity breaks ties.
- Posters are stored as https links, not uploaded files.
- Not every film on TMDB has a trailer or an Indian certificate; an admin can add them.

## Live deployment (Vercel)
- `pyproject.toml` tells Vercel the web entry point, the Celery worker (`worker.py`) and the build script.
- `build.py` runs migrations and `setup_live` on each deployment.
- Database: PostgreSQL through `DATABASE_URL` (SQLite is still used on a laptop).
- Background email: Celery through Vercel Queues (a beta Vercel feature).
- Environment variables to set in Vercel: `SECRET_KEY`, `TMDB_READ_TOKEN`, `EMAIL_HOST_USER`,
  `EMAIL_HOST_PASSWORD`, `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `DEMO_PASSWORD`. Never commit their values.

## Real movie data (TMDB)
1. Create a free account at themoviedb.org and request a developer API key (non-commercial use).
2. Put the "API Read Access Token" in `.env` as `TMDB_READ_TOKEN=`.
3. `python manage.py import_movies --hide-sample`

To add newer and upcoming movies: `python manage.py import_movies --upcoming-months 4 --per-language 20`.
On Vercel, set `REFRESH_MOVIES=1`, redeploy once, then delete the variable.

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
| movies/reviews.py | Who may review, average rating |
| movies/youtube.py | Safe trailer links |
| movies/test*.py | Automated tests |

## How it works
- **Exists:** city, theater, date and timing must all match the same show, and no movie is listed twice.
- **Subquery:** lowest price and popularity are calculated by the database.
- **select_related / prefetch_related:** the number of queries does not grow with the number of movies.
- **Paginator:** only 8 movies are loaded per page, and `paginator.count` gives the match count.
- **Recommendations:** genre and language of booked movies score 3, of viewed movies 1.
  Booked movies are left out. Users with no history see popular movies.

## Current limits
- Payment is made with Razorpay in test mode (see README_TASK4.md). The reference stored on a booking is the Razorpay transaction ID (pay_...); TEST- references only appear in older tests.
- Every screen has the same 40-seat layout.
- SQLite on a laptop; PostgreSQL on the live site.
- Title search uses `icontains`, which a normal index does not speed up.
- Recommendations rank at most 200 candidate movies.
