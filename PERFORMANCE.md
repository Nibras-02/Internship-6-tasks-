# Dashboard performance (Task 6)

Measured on PostgreSQL 16 in a development container with 120,062 bookings.
Times are medians and will differ on other machines and on the live site.

## Results

| What | Time |
|---|---|
| Whole dashboard, last 30 days (15 database queries) | 59 ms |
| Whole dashboard, last 365 days | 243 ms |
| Monthly revenue for a year, adding up rows in Python | 1626 ms |
| Monthly revenue for a year, ORM aggregation | 57 ms |
| Movie list page | 108 ms |
| CSV of all bookings for a year (14.6 MB) | 2.5 s |

Effect of the new indexes, for a 7 day range:

| Query | Without | With |
|---|---|---|
| Revenue total | 5.4 ms | 0.7 ms |
| Cancellations and refunds | 3.6 ms | 0.8 ms |
| Occupancy | 3.3 ms | 2.6 ms |
| New users | 1.2 ms | 1.2 ms (no measurable change) |

## What makes it fast

1. **The database does the sums.** `Sum`, `Count`, `Trunc` and `ExtractHour` return a few rows
   instead of sending every booking to Python (about 28 times faster in the test above).
2. **Indexes** on booking created_at, booking cancelled_at, show start_time and
   user date_joined let the database jump to the requested dates.
3. **Fixed number of queries.** It does not grow with the number of bookings (there is a test for this).
4. **Stored amount.** Each booking keeps the money paid, so revenue needs no price calculation
   and does not change if a show price is edited later.
5. **Streaming CSV.** Rows are read in chunks and sent as they are written.

"Real time" here means the page fetches new numbers every 15 seconds. Nothing is cached.

## A problem found and fixed

The first index was on booking (status, created_at). It was fine on PostgreSQL, but SQLite picked it
for the movie popularity query and read every confirmed booking once per movie. With 120,000 bookings
the movie page took 2.3 s. An index on created_at alone (migration 0009) brought it to 0.17 s.
Lesson: an index can also slow a query down, so measure on every database you use.
