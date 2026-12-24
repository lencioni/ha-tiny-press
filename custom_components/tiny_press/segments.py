"""Built-in segments for per-person slips (see ``slips.py``)."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta
from functools import partial
import logging
import random
import re
from typing import Any

from homeassistant.const import UnitOfSpeed, UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import SpeedConverter, TemperatureConverter

from .const import Difficulty, PrintType
from .fetch import FetchError, async_fetch_feed, feeds_from_options, find_feed
from .generators import (
    crossword as crossword_gen,
    day_weather,
    jokes,
    maze as maze_gen,
    morning,
    sudoku as sudoku_gen,
    word_search as word_search_gen,
)
from .generators.data import load_json
from .generators.observances import Observance
from .generators.rotation import EPOCH, pool_index
from .generators.weather import WeatherReport
from .profiles import grade_number
from .render import slip_layout as draw
from .slips import Block, Segment, SlipContext

_LOGGER = logging.getLogger(__name__)


async def _weather(ctx: SlipContext) -> WeatherReport | None:
    from .services import async_weather_report  # noqa: PLC0415

    try:
        return await async_weather_report(ctx.hass, ctx.coordinator)
    except ServiceValidationError:
        return None


async def async_calendar_events(
    ctx: SlipContext, calendars: list[str], start: date, days: int = 1
) -> dict[str, list[dict[str, Any]]]:
    """Read raw calendar events for ``days`` days from ``start``."""
    known = [c for c in calendars if ctx.hass.states.get(c)]
    if not known:
        return {}
    zone = dt_util.get_default_time_zone()
    first, _end = morning.day_bounds(start, zone)
    _start, last = morning.day_bounds(start + timedelta(days=days - 1), zone)
    response = await ctx.hass.services.async_call(
        "calendar",
        "get_events",
        {
            "entity_id": known,
            "start_date_time": first.isoformat(),
            "end_date_time": last.isoformat(),
        },
        blocking=True,
        return_response=True,
    )
    return {
        entity: (data or {}).get("events") or []
        for entity, data in (response or {}).items()
    }


def event_day(event: dict[str, Any]) -> date:
    """Return the local day a raw calendar event starts on."""
    start = str(event["start"])
    if "T" not in start:
        return date.fromisoformat(start)
    moment = datetime.fromisoformat(start.replace("Z", "+00:00"))
    return (dt_util.as_local(moment) if moment.tzinfo else moment).date()


async def header(ctx: SlipContext) -> Block:
    """Name and date."""
    style = ctx.settings.get("style", "greeting")
    items = await ctx.hass.async_add_executor_job(load_json, "greetings.json")
    # The same greeting for everyone, so a household can say it to each other.
    days = (ctx.day - EPOCH).days
    greeting = items[pool_index(len(items), days, "greeting")]
    facts = greeting.get("facts") or [{"text": ""}]
    return Block(
        partial(
            draw.header,
            name=ctx.profile.name,
            day=ctx.day,
            greeting=greeting,
            style=style,
            fact=facts[days // len(items) % len(facts)]["text"],
        )
    )


async def _recognized(ctx: SlipContext) -> list[Observance]:
    from .services import _async_public_holidays, recognized_days  # noqa: PLC0415

    public = await _async_public_holidays(ctx.hass, ctx.coordinator, ctx.day)
    return recognized_days(ctx.hass, ctx.coordinator, ctx.day, public)


async def holiday(ctx: SlipContext) -> Block | None:
    """Today's recognized day, with its picture."""
    found = await _recognized(ctx)
    if not found:
        return None
    first = found[0]
    return Block(
        partial(
            draw.holiday,
            name=first.name,
            text=first.banner,
            also=tuple(o.name for o in found[1:3]),
        )
    )


async def weather(ctx: SlipContext) -> Block | None:
    """One line of weather (``rain`` False: without the chance of rain)."""
    report = await _weather(ctx)
    return (
        Block(partial(draw.weather, report=report, rain=ctx.settings.get("rain", True)))
        if report
        else None
    )


async def _hourly(ctx: SlipContext, entity_id: str) -> list[dict[str, Any]]:
    """Read an hourly forecast, with each hour's local time as ``when``."""
    try:
        response = await ctx.hass.services.async_call(
            "weather",
            "get_forecasts",
            {"entity_id": entity_id, "type": "hourly"},
            blocking=True,
            return_response=True,
        )
    except HomeAssistantError as err:
        _LOGGER.debug("No hourly forecast from %s: %s", entity_id, err)
        return []
    found = ((response or {}).get(entity_id) or {}).get("forecast") or []
    return [
        {**item, "when": dt_util.as_local(when)}
        for item in found
        if (when := dt_util.parse_datetime(str(item.get("datetime"))))
    ]


async def day_chart(ctx: SlipContext) -> Block | None:
    """Chart the day's temperature and chance of rain, 6 AM to 9 PM.

    Under it: wind chill or heat index, dew point, UV and wind, each only when
    it matters. ``uv`` can name another weather entity that forecasts UV.
    """
    from .services import weather_entity  # noqa: PLC0415

    try:
        entity_id = weather_entity(ctx.hass, ctx.coordinator)
    except ServiceValidationError:
        return None
    state = ctx.hass.states.get(entity_id)
    units = state.attributes if state else {}
    t_unit = units.get("temperature_unit") or UnitOfTemperature.FAHRENHEIT
    w_unit = units.get("wind_speed_unit") or UnitOfSpeed.MILES_PER_HOUR

    def fahrenheit(value: float | None) -> float | None:
        if value is None:
            return None
        return TemperatureConverter.convert(value, t_unit, UnitOfTemperature.FAHRENHEIT)

    uv_entity = ctx.settings.get("uv")
    uv = {
        item["when"].hour: item.get("uv_index")
        for item in (await _hourly(ctx, uv_entity) if uv_entity else [])
        if item["when"].date() == ctx.day
    }
    hours = [
        day_weather.Hour(
            hour=item["when"].hour,
            temp=temp,
            rain=item.get("precipitation_probability") or 0,
            dew_point=fahrenheit(item.get("dew_point")),
            humidity=item.get("humidity"),
            wind=SpeedConverter.convert(
                item.get("wind_speed") or 0, w_unit, UnitOfSpeed.MILES_PER_HOUR
            ),
            uv=item.get("uv_index", uv.get(item["when"].hour)),
            condition=str(item.get("condition") or ""),
        )
        for item in await _hourly(ctx, entity_id)
        if item["when"].date() == ctx.day
        and 6 <= item["when"].hour <= 21
        and (temp := fahrenheit(item.get("temperature"))) is not None
    ]
    if len(hours) < 4:  # too late in the day for a chart
        return None
    return Block(partial(draw.day_chart, hours=hours, notes=day_weather.notes(hours)))


async def wear(ctx: SlipContext) -> Block | None:
    """Pictures of what to wear, for right after ``weather`` or ``day_chart``.

    ``big``: with a large weather picture, on its own.
    """
    report = await _weather(ctx)
    if report is None:
        return None
    today = next((d for d in report.days if d.day == ctx.day), None)
    condition = (today.condition if today else None) or report.condition
    temps = [today.high, today.low] if today else []
    known = [t for t in temps if t is not None] or [report.temperature]
    if known[0] is None:
        return None
    warm, cold = max(known), min(known)
    if "C" in report.temp_unit:
        warm, cold = warm * 9 / 5 + 32, cold * 9 / 5 + 32
    return Block(
        partial(
            draw.wear,
            clothes=clothes_for(warm, cold, condition),
            condition=condition,
            big=bool(ctx.settings.get("big")),
        )
    )


def clothes_for(warm: float, cold: float, condition: str | None) -> tuple[str, ...]:
    """Pictures for a day's high and low (°F) and its weather."""
    sky = condition or ""
    wet = "rain" in sky or sky == "pouring"
    snowy = "snow" in sky
    if warm < 40:
        out = ["\U0001f9e5", "\U0001f9e3", "\U0001f9e4"]  # coat, scarf, gloves
    elif warm < 60:
        out = ["\U0001f9e5", "\U0001f456"]  # coat, trousers
    elif warm < 75:
        out = ["\U0001f455", "\U0001f456"]  # t-shirt, trousers
        if cold < 50:
            out.append("\U0001f9e5")
    else:
        out = ["\U0001f455", "\U0001fa73", "\U0001f9e2"]  # t-shirt, shorts, cap
    if snowy or warm < 25:
        out.append("\U0001f97e")  # boots
    if wet and not snowy:
        out.append("\u2602")  # umbrella
    return tuple(out)


async def async_events(ctx: SlipContext) -> list[morning.Event]:
    """Read today's events from the ``calendars`` setting.

    Titles containing any of ``skip`` are left out (another segment has them).
    """
    raw = await async_calendar_events(ctx, ctx.settings.get("calendars", []), ctx.day)
    found, _more = morning.build_events(raw, ctx.day, dt_util.as_local)
    skip = [str(s).lower() for s in ctx.settings.get("skip", [])]
    return [e for e in found if not any(s in e.title.lower() for s in skip)]


async def events(ctx: SlipContext) -> Block | None:
    """List today's events, with the settings of ``async_events``."""
    if not (found := await async_events(ctx)):
        return None
    title = ctx.settings.get("title", "Today")
    rows = [("" if e.all_day else e.when, draw.printable(e.title)) for e in found]
    return Block(partial(draw.event_list, title=title, rows=rows))


WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
ON_DAYS = re.compile(
    r"((?:(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?s?"
    r"(?:\s*,\s*|\s+and\s+|\s*&\s*)?)+):\s*(.+)",
    re.IGNORECASE,
)


def job_on(text: str, day: date) -> str | None:
    """Return a job without its weekdays, or None on another day."""
    if not (found := ON_DAYS.fullmatch(text.strip())):
        return text
    days = re.findall(r"[a-z]+", found[1].lower())
    return found[2] if WEEKDAYS[day.weekday()] in {d[:3] for d in days} else None


async def async_jobs(ctx: SlipContext) -> list[str]:
    """List today's jobs.

    Settings: ``weekly`` ({0: ["..."]}, Monday is 0), ``calendar`` (a list of
    (calendar, word, text): prints the text on days the calendar has an event
    with that word in its title) and ``todos`` (to-do lists whose open items
    print: all of them each day, but "Tuesday: Laundry" on Tuesdays only).
    """
    items = list((ctx.settings.get("weekly") or {}).get(ctx.day.weekday(), []))
    from_calendar = ctx.settings.get("calendar", [])
    raw = await async_calendar_events(
        ctx, list({entity for entity, _word, _text in from_calendar}), ctx.day
    )
    items += [
        text
        for entity, word, text in from_calendar
        if any(
            word.lower() in str(event.get("summary", "")).lower()
            and str(event.get("start", ""))[:10] == ctx.day.isoformat()
            for event in raw.get(entity, [])
        )
    ]
    for entity in ctx.settings.get("todos", []):
        if ctx.hass.states.get(entity) is None:
            continue
        response = await ctx.hass.services.async_call(
            "todo",
            "get_items",
            {"entity_id": entity, "status": ["needs_action"]},
            blocking=True,
            return_response=True,
        )
        items += [
            job
            for i in ((response or {}).get(entity) or {}).get("items") or []
            if (job := job_on(str(i.get("summary") or ""), ctx.day))
        ]
    return [text for i in items if (text := draw.printable(i))]


async def jobs(ctx: SlipContext) -> Block | None:
    """Checkboxes for today's jobs, with the settings of ``async_jobs``."""
    if not (items := await async_jobs(ctx)):
        return None
    title = ctx.settings.get("title", "Jobs today")
    return Block(partial(draw.checklist, title=title, items=items, icon="broom"))


async def countdown(ctx: SlipContext) -> Block | None:
    """Days until the next event with ``match`` in its title."""
    match = str(ctx.settings.get("match", "")).lower()
    found = await next_event(ctx, match, int(ctx.settings.get("days", 45)))
    if found is None:
        return None
    label = str(ctx.settings.get("label") or draw.printable(str(found["summary"])))
    when = event_day(found)
    return Block(
        partial(draw.countdown, label=label, when=when, days=(when - ctx.day).days)
    )


async def next_event(ctx: SlipContext, match: str, days: int) -> dict[str, Any] | None:
    """Return the soonest event with ``match`` in its title, within ``days``."""
    raw = await async_calendar_events(
        ctx, ctx.settings.get("calendars", []), ctx.day, days
    )
    coming = [
        e
        for items in raw.values()
        for e in items
        if match in str(e.get("summary") or "").lower() and event_day(e) >= ctx.day
    ]
    return min(coming, key=event_day, default=None)


def birthday_name(title: str) -> str | None:
    """Return who an event like "Ann Smith's birthday" is for, else None."""
    found = re.fullmatch(r"(.+?)(?:['\u2019]s?)? birthday!?", title.strip(), re.I)
    name = found[1] if found else ""
    return name if name and name.lower() != "happy" else None


ROOMY = 2  # birthdays a day can have and still take a reminder


def _reminder_day(when: date, early: int, flex: int, names: Counter[date]) -> date:
    """Return the day to mention a birthday for the first time.

    That's ``early`` days ahead. If that day has more than ``ROOMY`` birthdays to
    print already, it's the least crowded day up to ``flex`` days from it.
    It depends on the calendar alone, so every slip works out the same day.
    """

    def rank(ahead: int) -> tuple[int, int]:
        day = when - timedelta(days=ahead)
        busy = names[day] + names[day + timedelta(days=1)]
        return max(busy, ROOMY), abs(ahead - early)

    best = min(range(early + flex, max(early - flex, 2) - 1, -1), key=rank)
    return when - timedelta(days=best)


async def async_birthdays(
    ctx: SlipContext,
) -> tuple[list[str], list[tuple[date, str]]]:
    """Read today's birthdays and the next ones.

    ``match``: only names with one of these in them. ``skip``: never these.
    ``days``: how far to look ahead (0: only today). ``limit``: how many
    upcoming ones at most, without ``early``.
    ``early``: instead of every day, show each one this many days ahead, then
    the day before and on the day. ``flex``: how many days the first of those
    may move off a crowded day, see ``_reminder_day``.
    """
    early, flex = (int(ctx.settings.get(key, 0)) for key in ("early", "flex"))
    ahead = early + flex if early else int(ctx.settings.get("days", 0))
    # The days a reminder could have moved to matter too, even past ones.
    back = 2 * flex if early else 0
    raw = await async_calendar_events(
        ctx,
        ctx.settings.get("calendars", []),
        ctx.day - timedelta(days=back),
        back + ahead + 1,
    )
    match = [str(n).lower() for n in ctx.settings.get("match", [])]
    skip = [str(n).lower() for n in ctx.settings.get("skip", [])]
    found: set[tuple[date, str]] = set()
    for event in (e for items in raw.values() for e in items):
        name = birthday_name(draw.printable(str(event.get("summary") or "")))
        when = event_day(event)
        if name is None or not -back <= (when - ctx.day).days <= ahead:
            continue
        low = name.lower()
        if (match and not any(m in low for m in match)) or any(s in low for s in skip):
            continue
        found.add((when, name))
    if early:
        names = Counter(when for when, _name in found)
        tomorrow = ctx.day + timedelta(days=1)
        found = {
            (when, name)
            for when, name in found
            if when in (ctx.day, tomorrow)
            or _reminder_day(when, early, flex, names) == ctx.day
        }
    today = sorted(name for when, name in found if when == ctx.day)
    coming = sorted((when, name) for when, name in found if when > ctx.day)
    if not early:  # a reminder left out wouldn't come back
        coming = coming[: int(ctx.settings.get("limit", 4))]
    return today, coming


async def birthday(ctx: SlipContext) -> Block | None:
    """List birthdays under a cake, with the settings of ``async_birthdays``."""
    today, coming = await async_birthdays(ctx)
    if not today and not coming:
        return None
    return Block(partial(draw.birthday, today=today, coming=coming))


def _told(ctx: SlipContext, kind: str) -> jokes.Joke:
    """Walk the bundled jokes or facts, no repeat until the list runs out."""
    items = load_json("jokes.json" if kind == jokes.JOKE else "facts.json")
    item = items[pool_index(len(items), ctx.turn, f"{ctx.profile.id}-{kind}")]
    if kind == jokes.JOKE:
        return jokes.Joke(kind, item["setup"], item["punchline"])
    return jokes.Joke(kind, item["fact"], credit=item.get("source"))


async def headlines(ctx: SlipContext) -> Block | None:
    """Newest headlines from a feed (``feed``: its name, else the morning feed).

    ``count`` is how many. ``busy`` ({"calendars": [...], "events": 5}) leaves
    them out on a day with that many timed events.
    """
    if busy := ctx.settings.get("busy"):
        raw = await async_calendar_events(ctx, busy["calendars"], ctx.day)
        todays, _more = morning.build_events(raw, ctx.day, dt_util.as_local)
        if sum(not e.all_day for e in todays) >= busy["events"]:
            return None
    options = ctx.coordinator.config_entry.options
    wanted = ctx.settings.get("feed") or options.get("morning_feed")
    feed = find_feed(feeds_from_options(options), wanted) if wanted else None
    if feed is None:
        return None
    count = int(ctx.settings.get("count", 3))
    try:
        parsed = await async_fetch_feed(ctx.hass, feed.url, count)
    except FetchError as err:
        _LOGGER.info("Couldn't read %s for a slip: %s", feed.name, err)
        return None
    items = [
        (draw.printable(i.title), i.short or i.link or "") for i in parsed.items[:count]
    ]
    if not items:
        return None
    title = ctx.settings.get("title") or feed.name
    qr = bool(ctx.settings.get("qr", True))
    return Block(partial(draw.headlines, title=title, items=items, qr=qr))


async def quote(ctx: SlipContext) -> Block:
    """Quote of the day, from the source picked in the settings."""
    from .services import _morning_quote  # noqa: PLC0415

    said = await _morning_quote(ctx.hass, ctx.coordinator)
    return Block(
        partial(draw.quote, said=said), credits=(said.credit,) if said.credit else ()
    )


async def joke(ctx: SlipContext) -> Block | None:
    """Tell a joke, with the punchline at the end (never on a solemn day)."""
    if any(o.solemn for o in await _recognized(ctx)):
        return None
    told = await ctx.hass.async_add_executor_job(_told, ctx, jokes.JOKE)
    return Block(
        partial(draw.passage, title="Joke", text=told.setup, icon="smile"),
        told=(("Joke", told.punchline),),
    )


async def fact(ctx: SlipContext) -> Block:
    """Give a fun fact."""
    told = await ctx.hass.async_add_executor_job(_told, ctx, jokes.FACT)
    return Block(
        partial(
            draw.passage,
            title="Fun fact",
            text=told.setup,
            icon="lightbulb",
        ),
        credits=(told.credit,) if told.credit else (),
    )


async def trivia(ctx: SlipContext) -> Block:
    """Ask a question from the ``topic`` list, with the answer at the end."""
    topic = ctx.settings.get("topic", "kid")
    items = (await ctx.hass.async_add_executor_job(load_json, "trivia.json"))[topic]
    item = items[pool_index(len(items), ctx.turn, f"{ctx.profile.id}-{topic}")]
    title = ctx.settings.get("title", "Trivia")
    return Block(
        partial(draw.passage, title=title, text=item["q"], icon="question"),
        told=((title, item["a"]),),
    )


async def word(ctx: SlipContext) -> Block:
    """Give the word of the day: a kid's own list, or the one adults share."""
    if ctx.profile.kind == "kid":
        items = await ctx.hass.async_add_executor_job(load_json, "kid_words.json")
        item = items[pool_index(len(items), ctx.turn, f"{ctx.profile.id}-word")]
        name, meaning, example = item["word"], item["means"], item["example"]
    else:
        found = await ctx.hass.async_add_executor_job(morning.word_for_day, ctx.day)
        name, meaning, example = found.word, found.definition, found.example
    return Block(partial(draw.word, name=name, meaning=meaning, example=example))


def _puzzle_id(ctx: SlipContext, kind: PrintType) -> str:
    return draw.make_print_id(random.Random(f"{kind}-{ctx.seed}"))


async def maze(ctx: SlipContext) -> Block:
    """Draw a maze at the kid's level."""
    level = Difficulty(ctx.profile.maze_difficulty or Difficulty.MEDIUM)
    puzzle = await ctx.hass.async_add_executor_job(
        partial(maze_gen.generate, level, ctx.seed, wide=True)
    )
    print_id = _puzzle_id(ctx, PrintType.MAZE)
    answer = {
        **puzzle.answer(),
        "seed": ctx.seed,
        "difficulty": level.value,
        "wide": True,
    }
    return Block(
        partial(draw.maze, puzzle=puzzle),
        ({"print_id": print_id, "type": PrintType.MAZE, "answer": answer},),
    )


async def word_search(ctx: SlipContext) -> Block:
    """Draw a word search for the kid's grade and interests."""
    grade = ctx.profile.puzzle_grade
    puzzle = await ctx.hass.async_add_executor_job(
        partial(
            word_search_gen.generate,
            grade,
            ctx.seed,
            interests=ctx.profile.interests,
        )
    )
    print_id = _puzzle_id(ctx, PrintType.WORD_SEARCH)
    answer = {**puzzle.answer(), "seed": ctx.seed, "grade": grade}
    return Block(
        partial(draw.word_search, puzzle=puzzle),
        ({"print_id": print_id, "type": PrintType.WORD_SEARCH, "answer": answer},),
    )


async def mini_sudoku(ctx: SlipContext) -> Block:
    """Draw a small sudoku: 4x4 up to grade 2, else 6x6."""
    kid = ctx.profile.kind == "kid"
    size = 4 if kid and grade_number(ctx.profile.math_level) <= 2 else 6
    level = ctx.profile.sudoku_difficulty or ("easy" if kid else ctx.profile.difficulty)
    puzzle = await ctx.hass.async_add_executor_job(
        sudoku_gen.generate, size, level, ctx.seed
    )
    print_id = _puzzle_id(ctx, PrintType.SUDOKU)
    return Block(
        partial(draw.mini_sudoku, puzzle=puzzle),
        ({"print_id": print_id, "type": PrintType.SUDOKU, "answer": puzzle.answer()},),
    )


async def crossword(ctx: SlipContext) -> Block:
    """Draw a small crossword, with its answers at the end of the slip."""
    puzzle = await ctx.hass.async_add_executor_job(
        crossword_gen.generate_small, ctx.profile.difficulty, ctx.seed
    )
    print_id = _puzzle_id(ctx, PrintType.CROSSWORD)
    words = ", ".join(
        f"{e.number}{e.direction[0].upper()} {e.word.capitalize()}"
        for e in sorted(puzzle.entries, key=lambda e: (e.direction, e.number))
    )
    return Block(
        partial(draw.crossword, puzzle=puzzle),
        (
            {
                "print_id": print_id,
                "type": PrintType.CROSSWORD,
                "answer": puzzle.answer(),
            },
        ),
        told=(("Crossword", words),),
    )


# Pre-readers: pictures only. The small line is for the grown-up.

COLORING = (
    "\U0001f436\U0001f431\U0001f430\U0001f98a\U0001f42e\U0001f437\U0001f438"
    "\U0001f435\U0001f422\U0001f40d\U0001f995\U0001f996\U0001f433\U0001f42c"
    "\U0001f41f\U0001f98b\U0001f41e\U0001f418\U0001f425\U0001f998\U0001f980"
    "\U0001f697\U0001f692\U0001f69c\U0001f682\U0001f681\U0001f680\u26f5"
    "\U0001f6b2\U0001f68c\U0001f691\U0001f69a\U0001f3e0\U0001f333\U0001f33b"
    "\U0001f353\U0001f36a\U0001f382\U0001f388\U0001f308\U0001f9f8"
)
# (first month and day, last month and day, pictures)
COLORING_SEASONS = (
    ((10, 15), (10, 31), "\U0001f383"),
    ((11, 18), (11, 30), "\U0001f983"),
    ((12, 1), (12, 26), "\U0001f384\U0001f385\U0001f98c\U0001f381\u26c4"),
    ((12, 27), (12, 31), "\u26c4"),
)
COUNTING = (
    "\U0001f41f\U0001f98b\U0001f41e\U0001f388\U0001f697\U0001f353\U0001f425"
    "\u2b50\U0001f34c\U0001f36a\U0001f986\U0001f422\U0001f33b"
)
MOVES = (
    ("\U0001f438", "Hop like a frog"),
    ("\U0001f427", "Waddle like a penguin"),
    ("\U0001f992", "Stretch up tall like a giraffe"),
    ("\U0001f418", "Stomp like an elephant"),
    ("\U0001f98b", "Flap like a butterfly"),
    ("\U0001f980", "Walk sideways like a crab"),
    ("\U0001f40d", "Wiggle like a snake"),
    ("\U0001f998", "Jump like a kangaroo"),
    ("\U0001f40e", "Gallop like a horse"),
    ("\U0001f422", "Crawl slowly like a turtle"),
    ("\U0001f64c", "Wave your arms way up high"),
    ("\U0001f300", "Spin around"),
    ("\U0001f680", "Crouch down, then blast off"),
)


def coloring_pool(day: date) -> str:
    """Pictures to choose from: only holiday ones close to a holiday."""
    for first, last, pictures in COLORING_SEASONS:
        if first <= (day.month, day.day) <= last:
            return pictures
    return COLORING


async def coloring(ctx: SlipContext) -> Block:
    """Give a big picture to color in."""
    pool = coloring_pool(ctx.day)
    glyph = pool[pool_index(len(pool), ctx.turn, f"{ctx.profile.id}-coloring")]
    return Block(partial(draw.big_picture, glyph=glyph))


async def counting(ctx: SlipContext) -> Block:
    """Give 1 to ``up_to`` pictures to count, with dots to touch."""
    rng = random.Random(ctx.seed)
    number = rng.randint(1, int(ctx.settings.get("up_to", 5)))
    return Block(partial(draw.counting, glyph=rng.choice(COUNTING), number=number))


async def move(ctx: SlipContext) -> Block:
    """Show a move to copy."""
    glyph, text = MOVES[pool_index(len(MOVES), ctx.turn, f"{ctx.profile.id}-move")]
    return Block(partial(draw.big_picture, glyph=glyph, caption=text, share=0.4))


async def sticker(ctx: SlipContext) -> Block:
    """Leave an empty circle for a sticker."""
    return Block(draw.sticker)


# Outlines on a 100 by 100 grid, in counting order, and parts already drawn.
DOTS: tuple[tuple[str, tuple[tuple[int, int], ...], tuple], ...] = (
    (
        "a star",
        (
            (50, 0),
            (62, 35),
            (98, 35),
            (69, 57),
            (80, 92),
            (50, 71),
            (20, 92),
            (31, 57),
            (2, 35),
            (38, 35),
        ),
        (),
    ),
    (
        "a house",
        ((50, 0), (95, 40), (95, 98), (5, 98), (5, 40)),
        (
            ("line", (40, 98, 40, 66, 60, 66, 60, 98)),
            ("line", (18, 48, 34, 48, 34, 62, 18, 62, 18, 48)),
        ),
    ),
    (
        "a fish",
        ((0, 50), (28, 22), (62, 26), (98, 8), (88, 50), (98, 92), (62, 74), (28, 78)),
        (("dot", (20, 44, 3)), ("line", (40, 34, 47, 50, 40, 66))),
    ),
    (
        "a sailboat",
        ((50, 0), (92, 62), (100, 70), (80, 98), (20, 98), (0, 70), (50, 66)),
        (("line", (62, 40, 62, 56)),),
    ),
    (
        "a heart",
        ((50, 24), (70, 4), (96, 14), (96, 46), (50, 96), (4, 46), (4, 14), (30, 4)),
        (
            ("dot", (36, 38, 3)),
            ("dot", (64, 38, 3)),
            ("line", (38, 56, 50, 64, 62, 56)),
        ),
    ),
    (
        "a kite",
        ((50, 0), (68, 18), (86, 36), (68, 64), (50, 92), (32, 64), (14, 36), (32, 18)),
        (("line", (50, 16, 50, 74)), ("line", (30, 36, 70, 36))),
    ),
    (
        "a crown",
        ((4, 18), (28, 48), (50, 6), (72, 48), (96, 18), (88, 92), (12, 92)),
        (("dot", (30, 74, 4)), ("dot", (50, 74, 4)), ("dot", (70, 74, 4))),
    ),
    (
        "a cat",
        ((10, 2), (36, 20), (64, 20), (90, 2), (96, 58), (70, 94), (30, 94), (4, 58)),
        (
            ("dot", (32, 48, 4)),
            ("dot", (68, 48, 4)),
            ("line", (44, 62, 56, 62, 50, 70, 44, 62)),
            ("line", (38, 78, 50, 72, 62, 78)),
        ),
    ),
    (
        "a rocket",
        ((50, 0), (72, 30), (72, 66), (94, 94), (50, 82), (6, 94), (28, 66), (28, 30)),
        (("dot", (50, 40, 9)),),
    ),
    (
        "a tree",
        ((50, 0), (90, 72), (60, 72), (60, 98), (40, 98), (40, 72), (10, 72)),
        (("dot", (50, 34, 3)), ("dot", (38, 56, 3)), ("dot", (62, 58, 3))),
    ),
)
# Who goes where, for the paths to trace.
TRIPS = (
    ("\U0001f98b", "\U0001f33b"),
    ("\U0001f697", "\U0001f3e0"),
    ("\U0001f435", "\U0001f34c"),
    ("\U0001f41f", "\U0001f433"),
    ("\U0001f680", "\u2b50"),
    ("\U0001f692", "\U0001f333"),
    ("\U0001f436", "\U0001f9f8"),
    ("\U0001f430", "\U0001f353"),
)


def _rng(ctx: SlipContext) -> random.Random:
    return random.Random(ctx.seed)


async def connect_dots(ctx: SlipContext) -> Block:
    """Numbered dots that make a picture."""
    name, points, extras = DOTS[
        pool_index(len(DOTS), ctx.turn, f"{ctx.profile.id}-connect_dots")
    ]
    return Block(partial(draw.connect_dots, points=points, extras=extras, name=name))


async def trace(ctx: SlipContext) -> Block:
    """Two dashed paths to trace."""
    rng = _rng(ctx)
    shapes = rng.sample(["straight", "wave", "zigzag"], 2)
    trips = rng.sample(TRIPS, 2)
    rows = [(a, b, shape) for (a, b), shape in zip(trips, shapes, strict=True)]
    return Block(partial(draw.trace, rows=rows))


async def odd_one_out(ctx: SlipContext) -> Block:
    """Four pictures, one of them different."""
    rng = _rng(ctx)
    same, other = rng.sample(COUNTING, 2)
    glyphs = [same] * 4
    glyphs[rng.randrange(4)] = other
    caption = "Which one is different?"
    return Block(partial(draw.picture_row, glyphs=glyphs, caption=caption))


async def pattern(ctx: SlipContext) -> Block:
    """Give a repeating row of two pictures, with room to draw the next."""
    pair = _rng(ctx).sample(COUNTING, 2)
    caption = "What comes next? Say it or draw it."
    return Block(
        partial(draw.picture_row, glyphs=[*pair, *pair], caption=caption, blank=True)
    )


async def hollow_name(ctx: SlipContext) -> Block:
    """Their name in letters to trace or color in."""
    return Block(partial(draw.hollow_name, name=ctx.profile.name))


SEGMENTS: dict[str, Segment] = {
    "header": header,
    "holiday": holiday,
    "headlines": headlines,
    "quote": quote,
    "weather": weather,
    "wear": wear,
    "day_chart": day_chart,
    "events": events,
    "jobs": jobs,
    "countdown": countdown,
    "birthday": birthday,
    "joke": joke,
    "fact": fact,
    "trivia": trivia,
    "word": word,
    "maze": maze,
    "word_search": word_search,
    "mini_sudoku": mini_sudoku,
    "crossword": crossword,
    "coloring": coloring,
    "counting": counting,
    "move": move,
    "sticker": sticker,
    "connect_dots": connect_dots,
    "trace": trace,
    "odd_one_out": odd_one_out,
    "pattern": pattern,
    "hollow_name": hollow_name,
}
