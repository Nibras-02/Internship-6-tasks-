"""Turn a postgres:// address into Django's database settings."""
from urllib.parse import parse_qsl, unquote, urlsplit


def postgres_from_url(url):
    parts = urlsplit(url)
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(parts.path.lstrip("/")),
        "USER": unquote(parts.username or ""),
        "PASSWORD": unquote(parts.password or ""),
        "HOST": parts.hostname or "",
        "PORT": parts.port or "",
        "OPTIONS": dict(parse_qsl(parts.query)),  # for example sslmode=require
        # Needed with pooled connections such as Neon's.
        "DISABLE_SERVER_SIDE_CURSORS": True,
    }
