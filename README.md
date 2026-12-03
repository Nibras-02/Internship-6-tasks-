# Movie Booking (Django)

## Task 1: Movie discovery
Title search; filters for genre, language, city, theater, release date, rating, show date and timing;
sorting by popularity, newest, rating and price; live match count; pagination; "Recommended for You".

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
| movies/tests.py | Automated tests |

## How it works
- **Exists:** city, theater, date and timing must all match the same show, and no movie is listed twice.
- **Subquery:** lowest price and popularity are calculated by the database.
- **select_related / prefetch_related:** the number of queries does not grow with the number of movies.
- **Paginator:** only 8 movies are loaded per page, and `paginator.count` gives the match count.
- **Recommendations:** genre and language of booked movies score 3, of viewed movies 1.
  Booked movies are left out. Users with no history see popular movies.

## Current limits
- Uses SQLite for now.
- Title search uses `icontains`, which a normal index does not speed up.
- No booking screen yet; bookings come from sample data or the admin.
- Rating is entered by the admin until reviews are added (Task 3).
- Recommendations rank at most 200 candidate movies.
