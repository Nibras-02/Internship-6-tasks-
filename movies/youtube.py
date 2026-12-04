"""Turn what an admin pastes into a safe YouTube video id."""
from urllib.parse import parse_qs, urlsplit

from .models import YOUTUBE_ID

HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtube-nocookie.com", "www.youtube-nocookie.com"}


def video_id(value):
    """Return the 11-character id, "" for empty input, or raise ValueError."""
    value = (value or "").strip()
    if not value or YOUTUBE_ID.fullmatch(value):
        return value

    parts = urlsplit(value)
    found = ""
    if parts.scheme in ("http", "https"):
        host = (parts.hostname or "").lower()
        path = parts.path.strip("/").split("/")
        if host == "youtu.be":
            found = path[0]
        elif host in HOSTS:
            if path[0] == "watch":
                found = parse_qs(parts.query).get("v", [""])[0]
            elif path[0] in ("embed", "shorts") and len(path) > 1:
                found = path[1]
    if not YOUTUBE_ID.fullmatch(found):
        raise ValueError("Paste a YouTube link such as https://www.youtube.com/watch?v=...")
    return found
