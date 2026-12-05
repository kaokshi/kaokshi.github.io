"""One registry of editorial channels, read by every Python consumer.

A new channel is added by appending one entry to config/editorial_channels.json.
The registry carries the genre, so the editorial rules follow the genre instead
of the channel key: a second science channel gets the same source and diagram
rules as the first one without touching the pipeline.

The file is validated once. A malformed registry must never silently widen or
narrow what the pipeline accepts, so a broken file raises instead of falling
back to a partial set of channels.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "config" / "editorial_channels.json"

REQUIRED_KEYS = {"key", "title", "studioTitle", "genre", "enabled", "blurb", "accent"}
GENRE_KEYS = {"label", "mode", "acceptsPhotos", "acceptsDiagrams", "acceptsIllustrations"}


def _load():
    raw = json.loads(REGISTRY.read_text(encoding="utf-8"))
    if (not isinstance(raw, dict) or raw.get("version") != 1
            or not isinstance(raw.get("channels"), list) or not raw["channels"]
            or not isinstance(raw.get("genres"), dict) or not raw["genres"]):
        raise ValueError("invalid_channel_registry")
    channels = {}
    for entry in raw["channels"]:
        if not isinstance(entry, dict) or set(entry) != REQUIRED_KEYS:
            raise ValueError("invalid_channel_registry")
        key = entry["key"]
        if (not isinstance(key, str) or not key or key in channels
                or not key.replace("_", "").isalnum()
                or not isinstance(entry["title"], str) or not entry["title"].strip()
                or not isinstance(entry["studioTitle"], str) or not entry["studioTitle"].strip()
                or not isinstance(entry["blurb"], str) or not entry["blurb"].strip()
                or not isinstance(entry["accent"], str) or not entry["accent"].startswith("#")
                or not isinstance(entry["enabled"], bool)):
            raise ValueError("invalid_channel_registry")
        genre = raw["genres"].get(entry["genre"])
        if not isinstance(genre, dict) or set(genre) != GENRE_KEYS:
            raise ValueError("invalid_channel_registry")
        if not isinstance(genre["label"], str) or not isinstance(genre["mode"], str):
            raise ValueError("invalid_channel_registry")
        if any(type(genre[flag]) is not bool for flag in
               ("acceptsPhotos", "acceptsDiagrams", "acceptsIllustrations")):
            raise ValueError("invalid_channel_registry")
        channels[key] = {**entry, "genreRules": genre}
    primary = raw.get("primary")
    if primary not in channels:
        raise ValueError("invalid_channel_registry")
    return channels, primary


CHANNELS, PRIMARY_CHANNEL = _load()

#: Channel keys in registry order. The primary channel keeps the original
#: storage key of its Studio session.
CHANNEL_KEYS = tuple(CHANNELS)
GENRES = {key: entry["genre"] for key, entry in CHANNELS.items()}


def channel_title(key):
    """The reader-facing channel name."""
    entry = CHANNELS.get(key)
    return entry["title"] if entry else None


def studio_title(key):
    """The name Dzen Studio prints in its workbooks."""
    entry = CHANNELS.get(key)
    return entry["studioTitle"] if entry else None


def genre(key):
    """The genre of a channel, or None for an unknown one."""
    entry = CHANNELS.get(key)
    return entry["genre"] if entry else None


def genre_rules(key):
    """The editorial rules of a channel's genre."""
    entry = CHANNELS.get(key)
    return entry["genreRules"] if entry else None


def channels_of_genre(name):
    """Every channel of one genre, in registry order."""
    return tuple(key for key in CHANNEL_KEYS if CHANNELS[key]["genre"] == name)


def enabled_channels():
    """Channels that may take an order right now."""
    return tuple(key for key in CHANNEL_KEYS if CHANNELS[key]["enabled"])


def is_genre(channel, name):
    """True when a channel belongs to a genre.

    The editorial rules follow the genre, so a second channel of the same
    genre inherits them without a second list of channel keys.
    """
    return genre(channel) == name


def channels_with_genre(name):
    """Every channel of one genre, as a set, for membership tests."""
    return frozenset(channels_of_genre(name))


#: Channels of each genre, as a set. The editorial rules follow the genre, so
#: a second channel of the same genre inherits them without a second list.
SCIENCE_CHANNELS = channels_with_genre("science")
LEGENDS_CHANNELS = channels_with_genre("legends")
CINEMA_CHANNELS = channels_with_genre("cinema")

