"""Download feeds and Wikiquote's quote of the day, on demand only.

Nothing here polls: a feed is fetched when someone prints it (or the morning
slip needs it). Downloads use Home Assistant's shared HTTP session with a
timeout and a size cap.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import json
import logging

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .generators import movies
from .generators.feeds import (
    DEFAULT_ITEMS,
    MAX_ITEMS,
    WIKIQUOTE_API_URL,
    WIKIQUOTE_URL,
    Feed,
    FeedError,
    parse_feed,
    wikiquote_api_html,
    wikiquote_quote,
)
from .store import TinyPressStore

_LOGGER = logging.getLogger(__name__)

TIMEOUT = aiohttp.ClientTimeout(total=15)
MAX_BYTES = 2 * 1024 * 1024
# Wikimedia asks automated clients to identify themselves.
USER_AGENT = "TinyPress/0.9 (Home Assistant integration; +https://github.com/thermitehash/ha-tiny-press)"
SETTING_LIVE_QUOTE_CACHE = "live_quote_cache"


class FetchError(Exception):
    """The download failed or wasn't a feed."""


DEFAULT_CHECK_MINUTES = 15
DEFAULT_QUIET_START = "21:00"
DEFAULT_QUIET_END = "07:00"
QUIET_MODES = ("skip", "morning")  # skip: drop quiet-hours items; morning: print after


@dataclass(frozen=True, slots=True)
class FeedConfig:
    """One feed from Configure → Feeds."""

    id: str
    name: str
    url: str
    items: int = DEFAULT_ITEMS
    # Auto-print a slip for each new item (off by default).
    auto_print: bool = False
    check_minutes: int = DEFAULT_CHECK_MINUTES
    auto_qr: bool = False

    @classmethod
    def from_dict(cls, data: dict) -> FeedConfig:
        """Build from stored options."""
        items = int(data.get("items") or DEFAULT_ITEMS)
        minutes = int(data.get("check_minutes") or DEFAULT_CHECK_MINUTES)
        return cls(
            str(data["id"]),
            str(data["name"]),
            str(data["url"]),
            max(1, min(MAX_ITEMS, items)),
            bool(data.get("auto_print", False)),
            max(5, min(1440, minutes)),
            bool(data.get("auto_qr", False)),
        )

    def as_dict(self) -> dict:
        """Return the stored form."""
        return {
            "id": self.id,
            "name": self.name,
            "url": self.url,
            "items": self.items,
            "auto_print": self.auto_print,
            "check_minutes": self.check_minutes,
            "auto_qr": self.auto_qr,
        }


def feeds_from_options(options: dict) -> list[FeedConfig]:
    """List the configured feeds, in order."""
    out = []
    for raw in options.get("feeds") or []:
        try:
            out.append(FeedConfig.from_dict(raw))
        except KeyError, TypeError, ValueError:
            continue
    return out


def find_feed(feeds: list[FeedConfig], wanted: str | None) -> FeedConfig | None:
    """Match an ID or name (loosely, as spoken), else the first feed."""
    if not feeds:
        return None
    if wanted:
        low = " ".join(wanted.lower().split())
        for feed in feeds:
            if low in (feed.id.lower(), feed.name.lower()):
                return feed
        for feed in feeds:  # "bbc" finds "BBC News"
            if low in feed.name.lower() or feed.name.lower() in low:
                return feed
        return None
    return feeds[0]


async def async_download(
    hass: HomeAssistant,
    url: str,
    *,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    max_bytes: int = MAX_BYTES,
) -> bytes:
    """GET a URL with a timeout and size cap."""
    session = async_get_clientsession(hass)
    try:
        async with session.get(
            url,
            timeout=TIMEOUT,
            params=params,
            headers={"User-Agent": USER_AGENT, **(headers or {})},
            allow_redirects=True,
        ) as resp:
            if resp.status != 200:
                raise FetchError(f"HTTP {resp.status}")
            data = bytearray()
            async for chunk in resp.content.iter_chunked(64 * 1024):
                data += chunk
                if len(data) > max_bytes:
                    raise FetchError("the feed is too large")
            return bytes(data)
    except (aiohttp.ClientError, TimeoutError) as err:
        raise FetchError(str(err) or type(err).__name__) from err


async def async_fetch_feed(hass: HomeAssistant, url: str, limit: int) -> Feed:
    """Download and parse a feed (parsing runs in the executor)."""
    data = await async_download(hass, url)
    try:
        return await hass.async_add_executor_job(parse_feed, data, limit)
    except FeedError as err:
        raise FetchError(str(err)) from err


async def async_live_quote(
    hass: HomeAssistant, store: TinyPressStore
) -> tuple[str, str] | None:
    """Today's Wikiquote quote and author, cached for the day; None on failure."""
    today = dt_util.now().date().isoformat()
    cached = store.get_setting(SETTING_LIVE_QUOTE_CACHE)
    if isinstance(cached, dict) and cached.get("day") == today:
        return cached["text"], cached["author"]
    found = None
    for url in (WIKIQUOTE_API_URL, WIKIQUOTE_URL):
        try:
            data = await async_download(hass, url)
        except FetchError as err:
            _LOGGER.info("Couldn't get Wikiquote's quote of the day: %s", err)
            continue
        if url == WIKIQUOTE_API_URL:
            data = wikiquote_api_html(data) or b""
        found = await hass.async_add_executor_job(wikiquote_quote, data)
        if found is not None:
            break
    if found is None:
        _LOGGER.info("No usable Wikiquote quote of the day; using a bundled one")
        return None
    store.set_setting(
        SETTING_LIVE_QUOTE_CACHE, {"day": today, "text": found[0], "author": found[1]}
    )
    return found


TMDB_SEARCH = "https://api.themoviedb.org/3/search/movie"
TMDB_POSTER = "https://image.tmdb.org/t/p/w500"  # about the paper's width
TMDB_CREDIT = "Poster from TMDB"


@dataclass(frozen=True, slots=True)
class MoviePoster:
    """A matched film and its poster image (raw bytes)."""

    title: str
    year: str
    image: bytes


def _tmdb_auth(key: str) -> tuple[dict[str, str], dict[str, str]]:
    """Query params and headers for a v3 API key or a v4 read access token."""
    key = key.strip()
    if key.startswith("eyJ"):  # a v4 read access token (a JWT)
        return {}, {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    return {"api_key": key}, {"Accept": "application/json"}


async def async_movie_poster(
    hass: HomeAssistant, key: str, outing: movies.MovieOuting, day: date
) -> MoviePoster | None:
    """Find the film on TMDB and download its poster; None when unsure.

    Errors are logged without the request, so the key never reaches a log.
    """
    params, headers = _tmdb_auth(key)
    in_cinema = movies.is_cinema(outing.location) or bool(
        movies.cinema_in_title(outing.event_title)
    )
    for query in outing.queries:
        try:
            raw = await async_download(
                hass,
                TMDB_SEARCH,
                params={**params, "query": query, "include_adult": "false"},
                headers=headers,
            )
            results = json.loads(raw).get("results") or []
        except (FetchError, ValueError, AttributeError) as err:
            _LOGGER.info("TMDB search failed: %s", type(err).__name__)
            return None
        match = movies.pick(results, query, day, in_cinema)
        if match is None:
            continue
        try:
            image = await async_download(hass, f"{TMDB_POSTER}{match['poster_path']}")
        except FetchError as err:
            _LOGGER.info("TMDB poster download failed: %s", type(err).__name__)
            return None
        title = str(match.get("title") or query)
        return MoviePoster(title, str(match.get("release_date") or "")[:4], image)
    return None
