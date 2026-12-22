"""Morning slip: today's date, weather, calendar events, to-dos and a bit of fun.

Pure: built from what Home Assistant returns for ``calendar.get_events`` and
``todo.get_items`` (any calendar or to-do integration works, Skylight
included once something exposes it). Manual printing only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
import random
from typing import Any

from .data import load_json
from .feeds import FeedItem
from .jokes import Joke
from .observances import Observance
from .sudoku import Sudoku
from .weather import WeatherReport

MAX_EVENTS = 10
MAX_TODOS_PER_LIST = 8
BOTTOM_PARTS = ("joke", "fact", "quote", "word", "puzzle")


def bottom_parts(value: Any) -> list[str]:
    """Return the parts picked for the slip's bottom, in the order picked.

    Older entries store one choice as a string: "none" is no parts, and
    v0.9.0's "feed" is now a quote (headlines are their own setting).
    """
    if value is None:
        value = "joke"
    picked = [value] if isinstance(value, str) else list(value)
    parts: list[str] = []
    for choice in picked:
        part = "quote" if choice == "feed" else choice
        if part in BOTTOM_PARTS and part not in parts:
            parts.append(part)
    return parts


MORNING_HEADLINES = 3


def is_busy(events: tuple[Event, ...], more: int, limit: int) -> bool:
    """Whether the day has at least ``limit`` timed events (0: never busy)."""
    timed = sum(1 for event in events if not event.all_day) + more
    return limit > 0 and timed >= limit


@dataclass(frozen=True, slots=True)
class Event:
    """One calendar event, ready to print."""

    when: str  # "All day" or "8:15 AM"
    title: str
    all_day: bool
    sort_key: tuple[int, str]
    location: str = ""  # shortened to one line; empty when not set


@dataclass(frozen=True, slots=True)
class Quote:
    """A public-domain quote (from ``quotes.json``)."""

    text: str
    author: str
    index: int | None = None
    credit: str | None = None  # printed under the author, e.g. Wikiquote


@dataclass(frozen=True, slots=True)
class Word:
    """A hard vocabulary word with its Open English WordNet definition."""

    word: str
    pos: str
    definition: str
    example: str | None = None
    index: int | None = None


def _pick_index(count: int, seed: int, recent: list[int] | None) -> int:
    """Pick a random index, avoiding the most recent picks (at most half the list)."""
    avoid = set((recent or [])[: count // 2])
    rng = random.Random(seed)
    return rng.choice([i for i in range(count) if i not in avoid])


def pick_quote(seed: int, recent: list[int] | None = None) -> Quote:
    """Quote of the day (executor: may read the data file)."""
    items = load_json("quotes.json")
    index = _pick_index(len(items), seed, recent)
    return Quote(items[index]["text"], items[index]["author"], index)


def pick_word(seed: int, recent: list[int] | None = None) -> Word:
    """Word of the day (executor: may read the data file)."""
    items = load_json("vocab.json")
    index = _pick_index(len(items), seed, recent)
    item = items[index]
    return Word(
        item["word"], item["pos"], item["definition"], item.get("example"), index
    )


WORD_ORDER_SEED = "tiny-press-word-of-the-day"


def word_for_day(day: date) -> Word:
    """Return the word of the day (executor: may read the data file).

    Every day takes the next word in one fixed, shuffled order of the whole
    list, so a day always gets the same word (however many slips print) and
    no word comes back until the list has gone round: with more than 365
    words, never within a year.
    """
    items = load_json("vocab.json")
    order = sorted(range(len(items)), key=lambda i: items[i]["word"])
    random.Random(WORD_ORDER_SEED).shuffle(order)
    index = order[day.toordinal() % len(order)]
    item = items[index]
    return Word(
        item["word"], item["pos"], item["definition"], item.get("example"), index
    )


@dataclass(frozen=True, slots=True)
class TodaysMovie:
    """A movie on today's calendar, matched to a film with a poster."""

    title: str  # the film's title as the movie database lists it
    year: str
    when: str  # "1:30 PM" ("" for all-day)
    where: str  # the cinema, shortened to one line
    poster: Any  # a PIL image
    credit: str


def movie_event(
    raw: dict[str, list[dict[str, Any]]], day: date, to_local: Any
) -> tuple[dict[str, Any], str] | None:
    """Today's first movie outing and its start time label, or None."""
    from .movies import detect  # noqa: PLC0415

    found = []
    for items in raw.values():
        for item in items:
            if detect(item) is None:
                continue
            start = str(item.get("start") or "")
            if "T" not in start:
                found.append(("", "", item))
                continue
            moment = datetime.fromisoformat(start.replace("Z", "+00:00"))
            local = to_local(moment) if moment.tzinfo else moment
            if local.date() == day:
                found.append((local.strftime("%H:%M"), _time_label(local), item))
    if not found:
        return None
    _key, when, item = min(found, key=lambda f: f[0] or "99")
    return item, when


@dataclass(frozen=True, slots=True)
class MorningSlip:
    """Everything on the slip."""

    day: date
    weather: WeatherReport | None
    events: tuple[Event, ...]
    more_events: int
    todos: tuple[tuple[str, tuple[str, ...]], ...] = ()  # (list name, items)
    joke: Joke | None = None
    fact: Joke | None = None
    puzzle: Sudoku | None = None
    quote: Quote | None = None
    word: Word | None = None
    headlines: tuple[str, tuple[FeedItem, ...]] | None = None  # (feed, items)
    headline_qr: bool = False  # a row of QR codes under the headlines
    movie: TodaysMovie | None = None  # a movie outing today, with its poster
    calendars_set: bool = True
    notes: tuple[str, ...] = field(default=())
    banner: Observance | None = None  # today's recognized day
    also: tuple[str, ...] = ()  # other days recognized today


MAX_LOCATION = 60


def short_location(value: Any) -> str:
    """One short line for an event's location ("" when there is none).

    Calendars often hold a full postal address over several lines, or a
    meeting link. Keep the first line, drop a trailing country, and keep at
    most the first two comma-separated parts ("12 Oak St, Springfield").
    """
    text = str(value or "").strip()
    if not text:
        return ""
    first = text.splitlines()[0]
    parts = [p.strip() for p in first.split(",") if p.strip()]
    if len(parts) > 2:
        parts = parts[:2]
    short = " ".join(", ".join(parts).split())
    if len(short) > MAX_LOCATION:
        short = short[: MAX_LOCATION - 1].rstrip() + "\u2026"
    return short


def _time_label(moment: datetime) -> str:
    return moment.strftime("%-I:%M %p")


def _whole_days(item: dict[str, Any]) -> bool:
    """Whether a timed event runs midnight to midnight, so is really all day."""
    start, end = str(item.get("start") or ""), str(item.get("end") or "")
    midnight = "T00:00:00"
    return midnight in start and midnight in end and start != end


def build_events(
    raw: dict[str, list[dict[str, Any]]],
    day: date,
    to_local: Any,
) -> tuple[tuple[Event, ...], int]:
    """Today's events from every calendar: all-day first, then by start time.

    ``raw`` maps calendar entity to its events. Duplicates (same title and
    start on two calendars) print once. Returns (events, how many more).
    """
    seen: set[tuple[str, str]] = set()
    events: list[Event] = []
    for items in raw.values():
        for item in items:
            title = " ".join(str(item.get("summary") or "").split())
            start = str(item.get("start") or "")
            if not title or not start:
                continue
            key = (title.lower(), start)
            if key in seen:
                continue
            seen.add(key)
            where = short_location(item.get("location"))
            if "T" not in start or _whole_days(item):
                events.append(Event("All day", title, True, (0, title.lower()), where))
                continue
            moment = datetime.fromisoformat(start.replace("Z", "+00:00"))
            local = to_local(moment) if moment.tzinfo else moment
            if local.date() < day:  # started yesterday, still going
                events.append(Event("Ongoing", title, False, (1, "00:00"), where))
                continue
            stamp = local.time().strftime("%H:%M")
            events.append(Event(_time_label(local), title, False, (2, stamp), where))
    events.sort(key=lambda e: e.sort_key)
    return tuple(events[:MAX_EVENTS]), max(0, len(events) - MAX_EVENTS)


def build_todos(
    raw: dict[str, tuple[str, list[dict[str, Any]]]],
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Unchecked items per list, in the order the lists were chosen."""
    out = []
    for name, items in raw.values():
        open_items = [
            " ".join(str(i.get("summary") or "").split())
            for i in items
            if i.get("status") != "completed"
        ]
        open_items = [i for i in open_items if i]
        if open_items:
            extra = len(open_items) - MAX_TODOS_PER_LIST
            shown = open_items[:MAX_TODOS_PER_LIST]
            if extra > 0:
                shown.append(f"+{extra} more")
            out.append((name, tuple(shown)))
    return tuple(out)


def day_bounds(day: date, tz: Any) -> tuple[datetime, datetime]:
    """Local midnight to the next midnight."""
    start = datetime.combine(day, time.min, tz)
    end = datetime.combine(day, time.max, tz)
    return start, end
