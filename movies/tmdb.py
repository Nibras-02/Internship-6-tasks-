"""A very small client for The Movie Database (TMDB) API, using only the standard library."""
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings

API_URL = "https://api.themoviedb.org/3"
IMAGE_URL = "https://image.tmdb.org/t/p/w500"
PHOTO_URL = "https://image.tmdb.org/t/p/w185"
BACKDROP_URL = "https://image.tmdb.org/t/p/w1280"


class TMDBError(Exception):
    """A problem the user can be told about."""


def get(path, **params):
    if not settings.TMDB_READ_TOKEN:
        raise TMDBError("TMDB_READ_TOKEN is empty. Add it to your .env file.")
    url = f"{API_URL}{path}?{urlencode(params)}"
    # The token goes in a header, so it never appears in a web address.
    request = Request(url, headers={"Authorization": f"Bearer {settings.TMDB_READ_TOKEN}", "Accept": "application/json"})
    try:
        with urlopen(request, timeout=20) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code == 401:
            raise TMDBError("TMDB rejected the token. Copy the 'API Read Access Token' again.")
        raise TMDBError(f"TMDB returned error {error.code}.")
    except (URLError, OSError) as error:
        raise TMDBError(f"Could not reach TMDB ({error}). Check your internet, or try another network.")
