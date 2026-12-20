"""Django settings for the movie booking project."""
import os
from pathlib import Path

from django.core.management.utils import get_random_secret_key

from config.database import postgres_from_url

BASE_DIR = Path(__file__).resolve().parent.parent

# Read KEY=value lines from a local ".env" file (never uploaded to GitHub).
env_file = BASE_DIR / ".env"
if env_file.exists():
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())

# Vercel sets VERCEL=1 on the live site. On your laptop it is not set.
ON_VERCEL = bool(os.environ.get("VERCEL"))

DEBUG = os.environ.get("DEBUG", "False" if ON_VERCEL else "True") == "True"

# No secret is written in the code. Without one in .env, development uses a
# random key (you are logged out whenever the server restarts).
SECRET_KEY = os.environ.get("SECRET_KEY")
if not SECRET_KEY:
    if not DEBUG:
        raise RuntimeError("Set SECRET_KEY before running with DEBUG=False")
    SECRET_KEY = get_random_secret_key()

ALLOWED_HOSTS = ["127.0.0.1", "localhost"] + os.environ.get("EXTRA_HOSTS", "").split()
if ON_VERCEL:
    ALLOWED_HOSTS.append(".vercel.app")
    # Vercel receives HTTPS and passes the request on; this tells Django it was HTTPS.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "movies",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "movies.context_processors.site",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# The name shown on the website. Change it here only.
SITE_NAME = "CineVerse"

# How long chosen seats are kept for one user before they are released.
SEAT_HOLD_SECONDS = 120

# Task 4: Razorpay payments, TEST MODE only. The keys come from .env (laptop) or Vercel
# environment variables (live site). They are never written in the code or in GitHub.
RAZORPAY_KEY_ID = os.environ.get("RAZORPAY_KEY_ID", "").strip()  # starts with rzp_test_ (public)
RAZORPAY_KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()  # SECRET, server only
RAZORPAY_WEBHOOK_SECRET = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "").strip()  # you choose it
PAYMENT_CURRENCY = "inr"

# The seats are held for SEAT_HOLD_SECONDS (2 minutes) from the moment they are chosen, and paying
# does NOT extend that. A payment must be finished before its hold ends; at least this many seconds
# must be left when the user presses Pay, otherwise the window could not be completed.
PAYMENT_MIN_SECONDS = 20

# A customer can cancel a booking (and get the money back) until this many minutes before the show starts.
# It is printed on every ticket and email. Admins can cancel at any time.
CANCELLATION_CUTOFF_MINUTES = 30

# Online: PostgreSQL from DATABASE_URL. On your laptop: a SQLite file.
DATABASE_URL = os.environ.get("DATABASE_URL", "")
if DATABASE_URL:
    DATABASES = {"default": postgres_from_url(DATABASE_URL)}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
            # SQLite has no row locks: take the write lock as a transaction starts, and wait for it.
            "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 20},
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"  # Vercel collects CSS and JavaScript here
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_REDIRECT_URL = "movie_list"
LOGOUT_REDIRECT_URL = "movie_list"

# Real movie data (https://www.themoviedb.org). Keep the token in .env only.
TMDB_READ_TOKEN = os.environ.get("TMDB_READ_TOKEN", "").strip()

# ---- Task 2: tickets, email and background tasks ----
# Used inside the QR code. On Vercel the live address is filled in automatically.
LIVE_HOST = os.environ.get("VERCEL_PROJECT_PRODUCTION_URL", "")
SITE_URL = os.environ.get("SITE_URL") or (f"https://{LIVE_HOST}" if LIVE_HOST else "http://127.0.0.1:8000")

EMAIL_HOST = os.environ.get("EMAIL_HOST", "smtp.gmail.com")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "True") == "True"
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "").replace(" ", "")
EMAIL_TIMEOUT = 15
DEFAULT_FROM_EMAIL = EMAIL_HOST_USER or "tickets@localhost"
# Without email details in .env, emails are only printed in the worker terminal.
if EMAIL_HOST_USER or "EMAIL_HOST" in os.environ:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# On Vercel tasks go through Vercel Queues; on your laptop through Redis (Memurai).
CELERY_BROKER_URL = "vercel://" if ON_VERCEL else os.environ.get("CELERY_BROKER_URL", "redis://127.0.0.1:6379/0")
CELERY_TASK_IGNORE_RESULT = True
# If Redis is down, give up quickly so the booking page is not held up.
CELERY_BROKER_TRANSPORT_OPTIONS = {} if ON_VERCEL else {"socket_connect_timeout": 2, "max_retries": 0}
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
# Seconds before the first email retry; the wait doubles each time.
# Shorter on Vercel, where a waiting task keeps a function running.
EMAIL_RETRY_BASE_SECONDS = int(os.environ.get("EMAIL_RETRY_BASE_SECONDS", "5" if ON_VERCEL else "30"))

# Show errors in the terminal / Vercel logs even when DEBUG is off.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"django.request": {"handlers": ["console"], "level": "ERROR"}},
}
