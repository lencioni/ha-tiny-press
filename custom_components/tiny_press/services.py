"""Actions (services) and the print jobs they build."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from functools import partial
import io
import logging
import math
from pathlib import Path
import re
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util
from PIL import Image
import voluptuous as vol

from . import jobs
from .ai import async_ai_joke, async_ai_spelling_clues, async_ai_story
from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_DIFFICULTY,
    ATTR_PATH,
    ATTR_PROFILE,
    ATTR_SEED,
    ATTR_SIZE,
    ATTR_TEXT,
    ATTR_TITLE,
    ATTR_TYPE,
    CONF_BUSY_EVENTS,
    CONF_CALENDARS,
    CONF_CUSTOM_DAYS,
    CONF_EXCLUDED_DAYS,
    CONF_HOLIDAY_CALENDARS,
    CONF_HOLIDAY_GROUPS,
    CONF_MORNING_BOTTOM,
    CONF_MORNING_FEED,
    CONF_MORNING_QR,
    CONF_PAPER_WIDTH,
    CONF_QUOTE_FEED,
    CONF_SCHOOL_DAY,
    CONF_SECULAR_DAYS,
    CONF_THEME,
    CONF_TMDB_KEY,
    CONF_TODOS,
    CONF_WEATHER,
    DEFAULT_BUSY_EVENTS,
    DOMAIN,
    EVENT_RATE_LIMITED,
    PAPER_80MM,
    PAPER_DOTS,
    SETTING_MAZE_DIFFICULTY,
    SETTING_MORNING_KID_DAY,
    SETTING_MORNING_LAST,
    SETTING_STORY_LENGTH,
    SETTING_SUDOKU_DIFFICULTY,
    TEXT_SIZES,
    Difficulty,
    PrintType,
    bottom_source,
)
from .coordinator import PrintJob, TinyPressConfigEntry, TinyPressCoordinator
from .fetch import (
    TMDB_CREDIT,
    FetchError,
    async_fetch_feed,
    async_live_quote,
    async_movie_poster,
    feeds_from_options,
    find_feed,
)
from .generators import (
    history,
    morning,
    movies,
    observances,
    spelling,
    sudoku as sudoku_gen,
)
from .generators.feeds import MAX_ITEMS, WIKIQUOTE_CREDIT
from .generators.jokes import Joke, pick_themed
from .generators.story import pick_offline
from .generators.weather import WeatherReport, build_report
from .limits import CONF_ANSWER_WAIT, DEFAULTS as LIMIT_DEFAULTS, KID_TYPES
from .profiles import ADULT, KID, Profile, load_profiles
from .recipes import (
    MAX_SERVINGS,
    async_preview_recipe,
    async_print_recipe,
    async_search,
)
from .slips import async_person_slip_job

_LOGGER = logging.getLogger(__name__)

SERVICE_PRINT = "print"
SERVICE_PREVIEW = "preview"
SERVICE_PRINT_ANSWERS = "print_answers"
ATTR_IGNORE_LIMITS = "ignore_limits"
ATTR_PRINT_ID = "print_id"
STORY_LENGTHS = ("short", "medium", "long")
SERVICE_PRINT_TEXT = "print_text"
SERVICE_PRINT_IMAGE = "print_image"

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}

_DIFFICULTY_WORDS: dict[Difficulty, tuple[str, ...]] = {
    Difficulty.EASY: (
        "easy",
        "easier",
        "easiest",
        "simple",
        "beginner",
        "little",
        "small",
        "baby",
        "gentle",
    ),
    Difficulty.MEDIUM: ("medium", "normal", "regular", "average", "middle", "moderate"),
    Difficulty.HARD: (
        "hard",
        "harder",
        "hardest",
        "tricky",
        "trickier",
        "difficult",
        "challenging",
        "tough",
        "big",
        "expert",
        "super hard",
    ),
}

ENTRY_FIELD = {vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string}

ATTR_RECIPE = "recipe"
ATTR_SERVINGS = "servings"
ATTR_INCLUDE_STEPS = "include_steps"
ATTR_QR = "qr"


def recipe_value(value: Any) -> int | str:
    """Return a recipe ID (number) or a name to search for."""
    if isinstance(value, bool):
        raise vol.Invalid("expected a recipe ID or name")
    if isinstance(value, int):
        return value
    text = " ".join(str(value or "").split())
    if not text or len(text) > 200:
        raise vol.Invalid("expected a recipe ID or name")
    return text


SERVINGS_FIELD = vol.All(vol.Coerce(float), vol.Range(min=0.25, max=MAX_SERVINGS))
RECIPE_OPTIONS = {
    vol.Optional(ATTR_SERVINGS): SERVINGS_FIELD,
    vol.Optional(ATTR_INCLUDE_STEPS, default=True): cv.boolean,
    vol.Optional(ATTR_QR, default=True): cv.boolean,
}
PRINT_SCHEMA = vol.Schema(
    {
        **ENTRY_FIELD,
        vol.Required(ATTR_TYPE): vol.In([t.value for t in PrintType]),
        vol.Optional(ATTR_PROFILE): cv.string,
        vol.Optional(ATTR_DIFFICULTY): cv.string,
        vol.Optional(ATTR_SEED): vol.All(vol.Coerce(int), vol.Range(min=0)),
        vol.Optional(ATTR_IGNORE_LIMITS, default=False): cv.boolean,
        vol.Optional(ATTR_RECIPE): recipe_value,
        **RECIPE_OPTIONS,
    }
)
PREVIEW_SCHEMA = vol.Schema(
    {
        **ENTRY_FIELD,
        vol.Required(ATTR_TYPE): vol.In([t.value for t in PrintType]),
        vol.Optional(ATTR_PROFILE): cv.string,
        vol.Optional(ATTR_DIFFICULTY): cv.string,
        vol.Optional(ATTR_SEED): vol.All(vol.Coerce(int), vol.Range(min=0)),
        vol.Optional(ATTR_RECIPE): recipe_value,
        **RECIPE_OPTIONS,
    }
)
PRINT_RECIPE_SCHEMA = vol.Schema(
    {**ENTRY_FIELD, vol.Required(ATTR_RECIPE): recipe_value, **RECIPE_OPTIONS}
)
SEARCH_RECIPES_SCHEMA = vol.Schema(
    {
        **ENTRY_FIELD,
        vol.Optional("query", default=""): vol.All(cv.string, vol.Length(max=100)),
        vol.Optional("limit", default=10): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=25)
        ),
    }
)
PRINT_STORY_SCHEMA = vol.Schema(
    {
        **ENTRY_FIELD,
        vol.Optional(ATTR_PROFILE): cv.string,
        vol.Optional("topic"): vol.All(cv.string, vol.Length(max=120)),
        vol.Optional("length"): vol.In(STORY_LENGTHS),
        vol.Optional("mode", default="standalone"): vol.In(("standalone", "serial")),
        vol.Optional(ATTR_IGNORE_LIMITS, default=False): cv.boolean,
    }
)
CONTINUE_STORY_SCHEMA = vol.Schema(
    {
        **ENTRY_FIELD,
        vol.Optional(ATTR_PROFILE): cv.string,
        vol.Optional("choice"): vol.All(vol.Upper, vol.In(("A", "B"))),
        vol.Optional("final", default=False): cv.boolean,
        vol.Optional("length"): vol.In(STORY_LENGTHS),
        vol.Optional(ATTR_IGNORE_LIMITS, default=False): cv.boolean,
    }
)
MORNING_SCHEMA = vol.Schema(
    {**ENTRY_FIELD, vol.Optional("kid_mode", default=False): cv.boolean}
)
HISTORY_SCHEMA = vol.All(
    vol.Schema(
        {
            **ENTRY_FIELD,
            vol.Required("entity_id"): vol.All(
                cv.entity_ids, vol.Length(min=1, max=history.MAX_SERIES)
            ),
            vol.Exclusive("hours", "period"): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=24 * 31)
            ),
            vol.Exclusive("days", "period"): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=31)
            ),
            vol.Exclusive("start", "period"): cv.datetime,
            vol.Optional("end"): cv.datetime,
            vol.Optional("style", default="graph"): vol.In(("graph", "table", "both")),
            vol.Optional("tall", default=False): cv.boolean,
            vol.Optional("grid", default=False): cv.boolean,
            vol.Optional("title"): vol.All(cv.string, vol.Length(max=60)),
        }
    ),
)
PRINT_FEED_SCHEMA = vol.Schema(
    {
        **ENTRY_FIELD,
        vol.Optional("feed"): cv.string,
        vol.Optional("items"): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=MAX_ITEMS)
        ),
        vol.Optional("qr", default=False): cv.boolean,
    }
)
PRINT_ANSWERS_SCHEMA = vol.Schema(
    {**ENTRY_FIELD, vol.Optional(ATTR_PRINT_ID): cv.string}
)
CHECK_ANSWERS_SCHEMA = vol.Schema(
    {
        **ENTRY_FIELD,
        vol.Required(ATTR_PRINT_ID): vol.All(cv.string, vol.Length(min=1, max=12)),
        vol.Optional("kid_mode", default=False): cv.boolean,
    }
)
PRINT_TEXT_SCHEMA = vol.Schema(
    {
        **ENTRY_FIELD,
        vol.Required(ATTR_TEXT): vol.All(cv.string, vol.Length(min=1, max=5000)),
        vol.Optional(ATTR_TITLE): cv.string,
        vol.Optional(ATTR_SIZE, default="normal"): vol.In(TEXT_SIZES),
    }
)
PRINT_IMAGE_SCHEMA = vol.Schema({**ENTRY_FIELD, vol.Required(ATTR_PATH): cv.string})
ATTR_CAMERA = "camera"
ATTR_PICTURE = "picture"
ATTR_STYLE = "style"
ASCII_STYLES = ("auto", "photo", "line")
PRINT_ASCII_SCHEMA = vol.All(
    vol.Schema(
        {
            **ENTRY_FIELD,
            vol.Exclusive(ATTR_PATH, "source"): cv.string,
            vol.Exclusive(ATTR_CAMERA, "source"): cv.entity_domain("camera"),
            vol.Exclusive(ATTR_PICTURE, "source"): cv.string,
            vol.Optional(ATTR_TITLE): vol.All(cv.string, vol.Length(max=60)),
            vol.Optional(ATTR_STYLE, default="auto"): vol.In(ASCII_STYLES),
        }
    ),
    cv.has_at_least_one_key(ATTR_PATH, ATTR_CAMERA, ATTR_PICTURE),
)


def normalize_difficulty(value: str | None, default: Difficulty) -> Difficulty:
    """Map loose words ("harder", "tricky", "a bit easy") to a difficulty."""
    if not value:
        return default
    words = re.sub(r"[^a-z ]", " ", value.lower()).split()
    phrase = " ".join(words)
    for difficulty, options in _DIFFICULTY_WORDS.items():
        if phrase in options:
            return difficulty
    for difficulty in (Difficulty.HARD, Difficulty.EASY, Difficulty.MEDIUM):
        if any(word in _DIFFICULTY_WORDS[difficulty] for word in words):
            return difficulty
    return default


def test_page_info(coordinator: TinyPressCoordinator) -> tuple[str, dict[str, str]]:
    """Paper width and the details printed on the test page."""
    entry = coordinator.config_entry
    paper = entry.data.get(CONF_PAPER_WIDTH, PAPER_80MM)
    return paper, {
        "Printer": f"{entry.data[CONF_HOST]}:{entry.data[CONF_PORT]}",
        "Paper": f"{paper} mm, {PAPER_DOTS[paper]} dots",
        "Longest print": f"{coordinator.max_length_mm} mm",
    }


def maze_difficulty(
    coordinator: TinyPressCoordinator,
    value: str | None,
    kid: Profile | None = None,
) -> Difficulty:
    """Loose difficulty text, else the kid's maze setting, else the select."""
    if kid is not None and kid.maze_difficulty:
        default = Difficulty(kid.maze_difficulty)
    else:
        default = Difficulty(
            coordinator.store.get_setting(SETTING_MAZE_DIFFICULTY, Difficulty.EASY)
        )
    return normalize_difficulty(value, default)


def recognized_days(
    hass: HomeAssistant,
    coordinator: TinyPressCoordinator,
    day: date,
    public: list[str] | None = None,
) -> list[observances.Observance]:
    """Days recognized today, from the Holidays and themes settings."""
    options = coordinator.config_entry.options
    return observances.todays(
        day,
        to_local=dt_util.as_local,
        latitude=hass.config.latitude,
        secular=set(options.get(CONF_SECULAR_DAYS, observances.SECULAR_DEFAULT)),
        picked_groups=set(options.get(CONF_HOLIDAY_GROUPS) or []),
        excluded=set(options.get(CONF_EXCLUDED_DAYS) or []),
        school_day=options.get(CONF_SCHOOL_DAY),
        custom=list(options.get(CONF_CUSTOM_DAYS) or []),
        public=public,
    )


def current_theme(
    hass: HomeAssistant, coordinator: TinyPressCoordinator
) -> tuple[observances.Theme | None, bool]:
    """Today's theme and whether it's a recognized day (not just the season).

    Auto: today's recognized day with a theme, else the season. Off: none.
    Anything else is a fixed theme.
    """
    choice = coordinator.config_entry.options.get(CONF_THEME, "auto")
    if choice == "off":
        return None, False
    if choice != "auto":
        return observances.theme(choice), False
    today = dt_util.now().date()
    for found in recognized_days(hass, coordinator, today):
        if found.theme is not None and found.group != "seasons":
            return found.theme, True
    season = observances.season_of(today, dt_util.as_local, hass.config.latitude)
    return observances.theme(season), False


async def async_themed_joke(
    hass: HomeAssistant,
    coordinator: TinyPressCoordinator,
    kind: str,
    theme: observances.Theme | None,
    recognized: bool,
) -> Joke | None:
    """Pick a recognized day's own joke or fact (None in a plain season).

    Seasons theme puzzles only: their small joke pools would repeat all season.
    """
    if theme is None or not recognized or not (theme.jokes or theme.fact_sources):
        return None
    if kind == "joke" and any(
        o.solemn for o in recognized_days(hass, coordinator, dt_util.now().date())
    ):
        return None
    seed = jobs.new_seed()
    return await hass.async_add_executor_job(
        pick_themed,
        kind,
        seed,
        theme.jokes,
        theme.fact_sources,
        coordinator.store.recent(kind),
    )


async def async_build_job(
    hass: HomeAssistant,
    coordinator: TinyPressCoordinator,
    kind: PrintType,
    *,
    profile: str | None = None,
    difficulty: str | None = None,
    seed: int | None = None,
) -> PrintJob | Callable[[], PrintJob]:
    """Return the job (or a builder to run in the executor) for one print type."""
    theme = current_theme(hass, coordinator)
    match kind:
        case PrintType.MAZE:
            kid = coordinator.kid_profile(profile)
            level = maze_difficulty(coordinator, difficulty, kid)
            return partial(
                jobs.maze_job, level, seed, kid.name, theme[0], kid.display_name
            )
        case PrintType.WORD_SEARCH:
            return partial(
                jobs.word_search_job, coordinator.kid_profile(profile), seed, theme[0]
            )
        case PrintType.MATH:
            return partial(jobs.math_job, coordinator.kid_profile(profile), seed)
        case PrintType.JOKE | PrintType.FACT:
            kid = coordinator.kid_profile(profile)
            joke = None
            if seed is None:
                joke = await async_themed_joke(hass, coordinator, kind.value, *theme)
            # Bundled human-written lists unless AI jokes are switched on;
            # a seed asks for a repeatable (bundled) pick.
            if joke is None and seed is None and coordinator.use_ai_jokes:
                joke = await async_ai_joke(
                    hass, coordinator.ai_task_entity, kind.value, kid
                )
            if joke is None:
                # A seeded pick ignores the rotation so it's repeatable.
                recent = [] if seed is not None else coordinator.store.recent(kind)
                joke = await hass.async_add_executor_job(
                    jobs.offline_joke, kind.value, seed, recent
                )
                if seed is None and joke.index is not None:
                    coordinator.store.remember(kind, joke.index)
            return jobs.joke_job(joke, kid)
        case PrintType.KID_PACK:
            kid = coordinator.kid_profile(profile)
            level = maze_difficulty(coordinator, difficulty, kid)
            return partial(jobs.kid_pack_job, kid, level, seed, theme[0])
        case PrintType.KID_SUDOKU:
            kid = coordinator.kid_profile(profile)
            level = (
                normalize_difficulty(difficulty, Difficulty.MEDIUM)
                if difficulty
                else None
            )
            return partial(jobs.kid_sudoku_job, kid, level, seed)
        case (
            PrintType.SPELLING
            | PrintType.SPELLING_SEARCH
            | PrintType.SPELLING_CROSSWORD
            | PrintType.SPELLING_PACK
        ):
            kid = coordinator.kid_profile(profile)
            todo_words = None
            if kid.spelling_todo:
                todo_words = await async_todo_words(hass, kid.spelling_todo, kid.name)
            try:
                found = jobs.spelling_words_for(todo_words)
            except ValueError as err:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="no_spelling_words",
                    translation_placeholders={"profile": kid.name},
                ) from err
            if kind in (PrintType.SPELLING_CROSSWORD, PrintType.SPELLING_PACK):
                seed = jobs.new_seed() if seed is None else seed
                picked = spelling.pick_words(found, seed)[: spelling.CROSSWORD_WORDS]
                clues = await async_spelling_clues(hass, coordinator, kid, picked)
                build_crossword = (
                    jobs.spelling_pack_job
                    if kind is PrintType.SPELLING_PACK
                    else jobs.spelling_crossword_job
                )
                return partial(build_crossword, kid, picked, clues, seed)
            build = (
                jobs.spelling_job
                if kind is PrintType.SPELLING
                else jobs.spelling_search_job
            )
            return partial(build, kid, found, seed)
        case (
            PrintType.SUDOKU
            | PrintType.CROSSWORD
            | PrintType.CRYPTOGRAM
            | PrintType.PUZZLE_PACK
        ):
            adult = coordinator.adult_profile(profile)
            base = Difficulty(adult.difficulty)
            level = normalize_difficulty(difficulty, base)
            sudoku_level = (
                level
                if difficulty
                else Difficulty(
                    coordinator.store.get_setting(SETTING_SUDOKU_DIFFICULTY, base)
                )
            )
            recent = [] if seed is not None else coordinator.store.recent("cryptogram")
            match kind:
                case PrintType.SUDOKU:
                    return partial(jobs.sudoku_job, sudoku_level, seed, adult.name)
                case PrintType.CROSSWORD:
                    return partial(
                        jobs.crossword_job, level, seed, adult.name, theme[0]
                    )
                case PrintType.CRYPTOGRAM:
                    return partial(jobs.cryptogram_job, level, seed, adult.name, recent)
                case _:
                    return partial(
                        jobs.puzzle_pack_job,
                        level,
                        sudoku_level,
                        seed,
                        adult.name,
                        recent,
                        theme=theme[0],
                    )
        case PrintType.MORNING_SLIP:
            return jobs.morning_job(
                await async_build_morning_slip(hass, coordinator, remember=False)
            )
        case PrintType.PERSON_SLIP:
            return await async_person_slip_job(hass, coordinator, profile)
        case PrintType.STORY:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="story_preview"
            )
        case PrintType.WEATHER:
            return jobs.weather_job(await async_weather_report(hass, coordinator))
        case PrintType.FEED:
            return await async_feed_job(hass, coordinator)
        case PrintType.HISTORY:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="history_print_type"
            )
        case PrintType.RECIPE | PrintType.MEAL_NOTE:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="recipe_required"
            )
        case _:
            paper, info = test_page_info(coordinator)
            return jobs.test_page_job(paper, info)


def weather_entity(hass: HomeAssistant, coordinator: TinyPressCoordinator) -> str:
    """Return the weather entity from the options, or the only one there is."""
    chosen = coordinator.config_entry.options.get(CONF_WEATHER)
    if chosen and hass.states.get(chosen):
        return chosen
    found = hass.states.async_entity_ids("weather")
    if not chosen and len(found) == 1:
        return found[0]
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="weather_not_set"
    )


async def async_weather_report(
    hass: HomeAssistant, coordinator: TinyPressCoordinator
) -> WeatherReport:
    """Read the weather entity and ask it for a daily (or twice-daily) forecast."""
    entity_id = weather_entity(hass, coordinator)
    state = hass.states.get(entity_id)
    assert state is not None
    forecast: list[dict[str, Any]] = []
    for kind in ("daily", "twice_daily"):
        try:
            response = await hass.services.async_call(
                "weather",
                "get_forecasts",
                {"entity_id": entity_id, "type": kind},
                blocking=True,
                return_response=True,
            )
        except HomeAssistantError as err:
            _LOGGER.debug("No %s forecast from %s: %s", kind, entity_id, err)
            continue
        forecast = ((response or {}).get(entity_id) or {}).get("forecast") or []
        if forecast:
            break
    return build_report(
        str(state.attributes.get("friendly_name") or entity_id),
        dict(state.attributes),
        state.state if state.state not in ("unknown", "unavailable") else None,
        forecast,
        to_local=dt_util.as_local,
    )


MAX_CLUES = 500  # cached AI clues, all kids together
CLUE_BATCH = 15  # words per AI request
CLUE_WAIT = 20.0  # at print time, don't keep a kid waiting longer per request


async def async_spelling_clues(
    hass: HomeAssistant,
    coordinator: TinyPressCoordinator,
    kid: Profile,
    words: list[str],
    *,
    wait_s: float = CLUE_WAIT,
    retry: bool = False,
) -> dict[str, str]:
    """AI-written clues for spelling words ({} without an AI task).

    Clues are kept per kid and word, so only new words go to the AI. The
    spelling watcher writes them ahead whenever a list changes, so a print
    normally finds them all ready. A word whose AI clue failed the checks
    prints as a scramble; only the watcher (``retry``) asks about it again,
    so a print never waits on it twice.
    """
    if not coordinator.ai_task_entity:
        return {}
    cache = coordinator.spelling_clues
    missing = [
        w
        for w in dict.fromkeys(words)
        if (kid.id, w) not in cache or (retry and not cache[(kid.id, w)])
    ]
    for start in range(0, len(missing), CLUE_BATCH):
        batch = missing[start : start + CLUE_BATCH]
        clues = await async_ai_spelling_clues(
            hass, coordinator.ai_task_entity, batch, kid, wait_s=wait_s
        )
        if not clues:
            break  # the AI isn't answering: don't wait again for the rest
        for word in batch:  # "" marks a clue that failed the checks
            if len(cache) >= MAX_CLUES:
                cache.pop(next(iter(cache)))
            cache[(kid.id, word)] = clues.get(word, "")
    return {w: c for w in words if (c := cache.get((kid.id, w)))}


async def async_todo_words(
    hass: HomeAssistant, entity_id: str, name: str
) -> list[str] | None:
    """Words still to learn from a to-do list (unchecked items).

    Checked-off items count as learned. Returns None if the list can't be
    read; raises if every word is learned.
    """
    try:
        response = await hass.services.async_call(
            "todo",
            "get_items",
            {"entity_id": entity_id},
            blocking=True,
            return_response=True,
        )
    except HomeAssistantError as err:
        _LOGGER.info("Can't read spelling list %s: %s", entity_id, err)
        return None
    items = ((response or {}).get(entity_id) or {}).get("items") or []
    todo = [i.get("summary", "") for i in items if i.get("status") != "completed"]
    if items and not todo:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="all_words_learned",
            translation_placeholders={"profile": name},
        )
    return todo


def check_limits(
    hass: HomeAssistant,
    coordinator: TinyPressCoordinator,
    kind: PrintType,
    profile: str | None,
) -> None:
    """Raise if this kid's limits block the print (and fire an event)."""
    kid = coordinator.kid_profile(profile)
    status = coordinator.limiter.status(kid.id)
    if status.next_print_at is None:
        return
    hass.bus.async_fire(
        EVENT_RATE_LIMITED,
        {
            "type": kind.value,
            "profile": kid.name,
            "reason": status.reason,
            "next_print_at": status.next_print_at.isoformat(),
        },
    )
    when = dt_util.as_local(status.next_print_at)
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=f"rate_limited_{status.reason}",
        translation_placeholders={"time": when.strftime("%-I:%M %p")},
    )


STORY_NOTIFICATION = f"{DOMAIN}_story_fallback"


def _story_fallback_notice(hass: HomeAssistant, reason: str, serial: bool) -> None:
    """Explain (in a notification, never on paper) why a bundled story printed."""
    why = (
        "No AI task entity is set (Configure → Settings)"
        if reason == "not_set"
        else "The AI task entity didn't return a usable story"
    )
    extra = (
        " Choose-your-own-adventure chapters need the AI, so tonight's chapter "
        "will wait; the story in progress is kept."
        if serial
        else ""
    )
    persistent_notification.async_create(
        hass,
        f"{why}, so Tiny Press printed one of its bundled stories instead.{extra}",
        title="Tiny Press bedtime story",
        notification_id=STORY_NOTIFICATION,
    )


async def async_story(
    hass: HomeAssistant,
    coordinator: TinyPressCoordinator,
    *,
    profile: str | None = None,
    topic: str | None = None,
    length: str | None = None,
    mode: str = "standalone",
    continuing: bool = False,
    choice: str | None = None,
    final: bool = False,
    ignore_limits: bool = False,
) -> dict[str, Any]:
    """Print a bedtime story, start a serial, or continue one."""
    kid = coordinator.kid_profile(profile)
    length = length or coordinator.store.get_setting(SETTING_STORY_LENGTH, "medium")
    limited = not ignore_limits and coordinator.limiter.enabled
    if limited:
        check_limits(hass, coordinator, PrintType.STORY, profile)
    series = coordinator.store.series(kid.id) if continuing else None
    if continuing and series is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_story_in_progress",
            translation_placeholders={"profile": kid.name},
        )
    serial = continuing or mode == "serial"
    story = None
    reason = "not_set"
    if coordinator.ai_task_entity:
        reason = "failed"
        story = await async_ai_story(
            hass,
            coordinator.ai_task_entity,
            kid,
            topic=topic or (series or {}).get("topic"),
            length=length,
            series=series,
            choice=choice,
            final=final,
            start_serial=serial and not continuing,
        )
    if story is None:
        story = await hass.async_add_executor_job(
            pick_offline, length, jobs.new_seed(), coordinator.store.recent("story")
        )
        coordinator.store.remember("story", story.title)
        _story_fallback_notice(hass, reason, serial)
    elif story.chapter:
        if final or not story.choices:
            coordinator.store.set_series(kid.id, None)
        else:
            history = [
                *(series or {}).get("history", []),
                *([choice] if choice else []),
            ]
            coordinator.store.set_series(
                kid.id,
                {
                    "title": (series or {}).get("title") or story.title,
                    "topic": topic or (series or {}).get("topic"),
                    "summary": story.summary,
                    "chapter": story.chapter,
                    "choices": dict(zip("AB", story.choices, strict=True)),
                    "history": history[-2:],
                },
            )
    response = await coordinator.async_print(jobs.story_job(story, kid, length))
    if limited:
        coordinator.limiter.record(response["length_mm"], kid.id)
        coordinator.async_update_listeners()
    return response


async def async_feed_job(
    hass: HomeAssistant,
    coordinator: TinyPressCoordinator,
    feed: str | None = None,
    items: int | None = None,
    qr: bool = False,
) -> PrintJob:
    """Fetch a configured feed and build its print."""
    feeds = feeds_from_options(coordinator.config_entry.options)
    if not feeds:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="no_feeds"
        )
    chosen = find_feed(feeds, feed)
    if chosen is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="feed_not_found",
            translation_placeholders={"feed": str(feed)},
        )
    count = items or chosen.items
    try:
        parsed = await async_fetch_feed(hass, chosen.url, count)
    except FetchError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="feed_failed",
            translation_placeholders={"feed": chosen.name, "error": str(err)},
        ) from err
    return jobs.feed_job(chosen.name, parsed, count, qr=qr)


async def async_print_feed(
    hass: HomeAssistant,
    coordinator: TinyPressCoordinator,
    feed: str | None = None,
    items: int | None = None,
    qr: bool = False,
) -> dict[str, Any]:
    """Print a feed's newest items. Not a kid print, so never limited."""
    job = await async_feed_job(hass, coordinator, feed, items, qr)
    return await coordinator.async_print(job)


async def _morning_quote(
    hass: HomeAssistant, coordinator: TinyPressCoordinator
) -> morning.Quote:
    """Get the quote from the bottom's source (Wikiquote or a feed), else bundled."""
    options = coordinator.config_entry.options
    source = bottom_source(options)
    if source == "online":
        live = await async_live_quote(hass, coordinator.store)
        if live is not None:
            return morning.Quote(live[0], live[1], None, WIKIQUOTE_CREDIT)
    elif source == "feed":
        chosen = find_feed(
            feeds_from_options(options), options.get(CONF_QUOTE_FEED) or ""
        )
        if chosen is not None and options.get(CONF_QUOTE_FEED):
            try:
                parsed = await async_fetch_feed(hass, chosen.url, 1)
            except FetchError as err:
                _LOGGER.info("Couldn't read %s for a quote: %s", chosen.name, err)
            else:
                if parsed.items:
                    item = parsed.items[0]
                    text = item.summary or item.title
                    author = item.title if item.summary else ""
                    if text:
                        return morning.Quote(text, author, None, chosen.name)
    picked = await hass.async_add_executor_job(
        morning.pick_quote, jobs.new_seed(), coordinator.store.recent("quote")
    )
    if picked.index is not None:
        coordinator.store.remember("quote", picked.index)
    return picked


async def _todays_movie(
    hass: HomeAssistant,
    coordinator: TinyPressCoordinator,
    raw_events: dict[str, list[dict[str, Any]]],
    today: date,
) -> morning.TodaysMovie | None:
    """Find a movie outing today and fetch its poster (needs a TMDB key)."""
    key = coordinator.config_entry.options.get(CONF_TMDB_KEY)
    if not key:
        return None
    found = morning.movie_event(raw_events, today, dt_util.as_local)
    if found is None:
        return None
    item, when = found
    outing = movies.detect(item)
    if outing is None:
        return None
    poster = await async_movie_poster(hass, key, outing, today)
    if poster is None:
        return None
    try:
        image = await hass.async_add_executor_job(_load_picture, poster.image)
    except OSError:
        _LOGGER.info("Couldn't read the poster for %s", poster.title)
        return None
    return morning.TodaysMovie(
        poster.title,
        poster.year,
        when,
        morning.short_location(item.get("location")),
        image,
        TMDB_CREDIT,
    )


async def _morning_headlines(
    hass: HomeAssistant, coordinator: TinyPressCoordinator
) -> tuple[str, tuple] | None:
    """Fetch the morning feed's newest headlines, or None if it can't be read."""
    options = coordinator.config_entry.options
    feeds = feeds_from_options(options)
    wanted = options.get(CONF_MORNING_FEED)
    chosen = find_feed(feeds, wanted) if wanted else None  # none picked: no feed
    if chosen is None:
        return None
    try:
        parsed = await async_fetch_feed(hass, chosen.url, morning.MORNING_HEADLINES)
    except FetchError as err:
        _LOGGER.info("Couldn't read %s for the morning slip: %s", chosen.name, err)
        return None
    return chosen.name, parsed.items[: morning.MORNING_HEADLINES]


async def _async_public_holidays(
    hass: HomeAssistant, coordinator: TinyPressCoordinator, today: date
) -> list[str]:
    """All-day events today on the chosen Holidays calendars."""
    options = coordinator.config_entry.options
    if "public" not in options.get(CONF_SECULAR_DAYS, observances.SECULAR_DEFAULT):
        return []
    calendars = [
        c for c in options.get(CONF_HOLIDAY_CALENDARS) or [] if hass.states.get(c)
    ]
    if not calendars:
        return []
    start, end = morning.day_bounds(today, dt_util.get_default_time_zone())
    try:
        response = await hass.services.async_call(
            "calendar",
            "get_events",
            {
                "entity_id": calendars,
                "start_date_time": start.isoformat(),
                "end_date_time": end.isoformat(),
            },
            blocking=True,
            return_response=True,
        )
    except HomeAssistantError as err:
        _LOGGER.info("Couldn't read holiday calendars: %s", err)
        return []
    names: dict[str, None] = {}
    for data in (response or {}).values():
        for event in (data or {}).get("events") or []:
            start_value = str(event.get("start") or "")
            summary = " ".join(str(event.get("summary") or "").split())
            summary = summary.replace(" (substitute)", " (observed)")
            if summary and "T" not in start_value and start_value == today.isoformat():
                names.setdefault(summary, None)
    return list(names)


async def async_morning_slip(
    hass: HomeAssistant,
    coordinator: TinyPressCoordinator,
    *,
    kid_mode: bool = False,
    kid: str | None = None,
) -> dict[str, Any]:
    """Print the morning slip (never limited; once a day per kid from kid mode)."""
    today = dt_util.now().date()
    kid_key = f"{SETTING_MORNING_KID_DAY}:{kid}" if kid else SETTING_MORNING_KID_DAY
    if kid_mode and coordinator.store.get_setting(kid_key) == today.isoformat():
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="morning_once_a_day"
        )
    slip = await async_build_morning_slip(hass, coordinator)
    response = await coordinator.async_print(jobs.morning_job(slip))
    if kid_mode:
        coordinator.store.set_setting(kid_key, today.isoformat())
    # Cards grey the Morning slip out once it's printed today, for everyone.
    coordinator.store.set_setting(SETTING_MORNING_LAST, dt_util.utcnow().isoformat())
    coordinator.async_update_listeners()
    return response


async def async_build_morning_slip(
    hass: HomeAssistant, coordinator: TinyPressCoordinator, *, remember: bool = True
) -> morning.MorningSlip:
    """Gather today's morning slip.

    A preview passes ``remember=False``, so it doesn't count its joke as told.
    """
    today = dt_util.now().date()
    options = coordinator.config_entry.options
    try:
        weather = await async_weather_report(hass, coordinator)
    except ServiceValidationError:
        weather = None  # no weather entity: the slip just skips the weather

    calendars = [c for c in options.get(CONF_CALENDARS) or [] if hass.states.get(c)]
    raw_events: dict[str, list[dict[str, Any]]] = {}
    if calendars:
        start, end = morning.day_bounds(today, dt_util.get_default_time_zone())
        try:
            response = await hass.services.async_call(
                "calendar",
                "get_events",
                {
                    "entity_id": calendars,
                    "start_date_time": start.isoformat(),
                    "end_date_time": end.isoformat(),
                },
                blocking=True,
                return_response=True,
            )
            raw_events = {
                entity: (data or {}).get("events") or []
                for entity, data in (response or {}).items()
            }
        except HomeAssistantError as err:
            _LOGGER.info("Couldn't read calendars for the morning slip: %s", err)
    events, more = morning.build_events(raw_events, today, dt_util.as_local)
    movie = await _todays_movie(hass, coordinator, raw_events, today)

    raw_todos: dict[str, tuple[str, list[dict[str, Any]]]] = {}
    for entity in options.get(CONF_TODOS) or []:
        state = hass.states.get(entity)
        if state is None:
            continue
        try:
            response = await hass.services.async_call(
                "todo",
                "get_items",
                {"entity_id": entity},
                blocking=True,
                return_response=True,
            )
        except HomeAssistantError as err:
            _LOGGER.info("Couldn't read %s for the morning slip: %s", entity, err)
            continue
        items = ((response or {}).get(entity) or {}).get("items") or []
        raw_todos[entity] = (
            str(state.attributes.get("friendly_name") or entity),
            items,
        )

    public = await _async_public_holidays(hass, coordinator, today)
    found = recognized_days(hass, coordinator, today, public)
    banner = found[0] if found else None
    also = tuple(o.name for o in found[1:3])
    theme = current_theme(hass, coordinator)

    parts = morning.bottom_parts(options.get(CONF_MORNING_BOTTOM))
    busy = morning.is_busy(
        events, more, int(options.get(CONF_BUSY_EVENTS, DEFAULT_BUSY_EVENTS))
    )
    if busy:  # a full calendar: one bottom part and no headlines
        parts = parts[:1]
    if "joke" in parts and any(o.solemn for o in found):
        # No jokes on a solemn day such as Yom Kippur: a fun fact instead.
        parts = [p for p in parts if p != "joke"]
        if "fact" not in parts:
            parts.append("fact")
    told: dict[str, Joke | None] = {"joke": None, "fact": None}
    puzzle = None
    quote = None
    word = None
    # Headlines from the picked feed are their own part of the slip.
    headlines = None if busy else await _morning_headlines(hass, coordinator)
    for part in parts:
        if part in ("joke", "fact"):
            kind = PrintType.JOKE if part == "joke" else PrintType.FACT
            kid = coordinator.kid_profile()
            told_one = None
            if theme[1]:  # a recognized day: its own joke or fact, when it has one
                told_one = await async_themed_joke(
                    hass, coordinator, kind.value, *theme
                )
            if told_one is None and coordinator.use_ai_jokes:
                told_one = await async_ai_joke(
                    hass, coordinator.ai_task_entity, kind.value, kid
                )
            if told_one is None:
                told_one = await hass.async_add_executor_job(
                    jobs.offline_joke, kind.value, None, coordinator.store.recent(kind)
                )
                if remember and told_one.index is not None:
                    coordinator.store.remember(kind, told_one.index)
            told[part] = told_one
        elif part == "quote":
            quote = await _morning_quote(hass, coordinator)
        elif part == "word":
            # The same word all day; no word repeats within a year.
            word = await hass.async_add_executor_job(morning.word_for_day, today)
        elif part == "puzzle":
            level = coordinator.adult_profile().difficulty
            puzzle = await hass.async_add_executor_job(
                sudoku_gen.generate, 6, level, jobs.new_seed()
            )
    return morning.MorningSlip(
        day=today,
        weather=weather,
        events=events,
        more_events=more,
        todos=morning.build_todos(raw_todos),
        joke=told["joke"],
        fact=told["fact"],
        puzzle=puzzle,
        quote=quote,
        word=word,
        headlines=headlines,
        headline_qr=bool(coordinator.config_entry.options.get(CONF_MORNING_QR, True)),
        movie=movie,
        calendars_set=bool(calendars),
        banner=banner,
        also=also,
    )


STATS_AFTER = timedelta(days=3)  # longer periods use hourly long-term statistics


def _fetch_states(
    hass: HomeAssistant, start: datetime, end: datetime, entity_ids: list[str]
) -> dict[str, list[Any]]:
    from homeassistant.components.recorder import (  # noqa: PLC0415
        history as rec_history,
    )

    return rec_history.get_significant_states(
        hass,
        start,
        end,
        entity_ids,
        include_start_time_state=True,
        significant_changes_only=False,
        no_attributes=True,
    )


def _fetch_stats(
    hass: HomeAssistant, start: datetime, end: datetime, entity_ids: list[str]
) -> dict[str, list[Any]]:
    from homeassistant.components.recorder.statistics import (  # noqa: PLC0415
        statistics_during_period,
    )

    return statistics_during_period(
        hass, start, end, set(entity_ids), "hour", None, {"mean", "min", "max"}
    )


async def async_print_history(
    hass: HomeAssistant,
    coordinator: TinyPressCoordinator,
    entity_ids: list[str],
    *,
    start: datetime,
    end: datetime,
    style: str = "graph",
    tall: bool = False,
    grid: bool = False,
    title: str | None = None,
) -> dict[str, Any]:
    """Print one to three entities' history (not a kid print: never limited)."""
    if "recorder" not in hass.config.components:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="history_unavailable"
        )
    from homeassistant.components.recorder import get_instance  # noqa: PLC0415

    recorder = get_instance(hass)
    raw = await recorder.async_add_executor_job(
        _fetch_states, hass, start, end, entity_ids
    )
    stats: dict[str, list[Any]] = {}
    if end - start > STATS_AFTER:
        stats = await recorder.async_add_executor_job(
            _fetch_stats, hass, start, end, entity_ids
        )
    series = []
    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        name = (
            str(state.attributes.get("friendly_name") or entity_id)
            if state
            else entity_id
        )
        unit = str(state.attributes.get("unit_of_measurement") or "") if state else ""
        rows = [
            (max(s.last_changed, start), s.state)
            for s in raw.get(entity_id, [])
            if hasattr(s, "state")
        ]
        known = [r for r in rows if r[1].lower() not in history.UNAVAILABLE]
        numeric = bool(known) and sum(
            history.to_float(v) is not None for _t, v in known
        ) >= 0.8 * len(known)
        if numeric and stats.get(entity_id):
            series.append(history.stats_series(entity_id, name, unit, stats[entity_id]))
        elif numeric:
            series.append(history.numeric_series(entity_id, name, unit, rows))
        elif known:
            series.append(history.state_series(entity_id, name, rows, end, start))
        else:
            series.append(history.Series(entity_id, name, unit))
    names = ", ".join(s.name for s in series)
    report = history.HistoryReport(
        title=title or (names if len(names) <= 40 else "Sensor history"),
        start=start,
        end=end,
        series=tuple(series),
        style=style,
        tall=tall,
        grid=grid,
    )
    return await coordinator.async_print(jobs.history_job(report))


async def async_print_type(
    hass: HomeAssistant,
    coordinator: TinyPressCoordinator,
    kind: PrintType,
    *,
    profile: str | None = None,
    difficulty: str | None = None,
    seed: int | None = None,
    ignore_limits: bool = False,
) -> dict[str, Any]:
    """Print one type. Shared by the ``print`` action and the buttons."""
    if kind is PrintType.MORNING_SLIP:
        return await async_morning_slip(hass, coordinator)
    if kind is PrintType.STORY:
        return await async_story(
            hass, coordinator, profile=profile, ignore_limits=ignore_limits
        )
    if kind is PrintType.FEED:
        return await async_print_feed(hass, coordinator)
    limited = kind in KID_TYPES and not ignore_limits and coordinator.limiter.enabled
    if limited:
        check_limits(hass, coordinator, kind, profile)
    job = await async_build_job(
        hass,
        coordinator,
        kind,
        profile=profile,
        difficulty=difficulty,
        seed=seed,
    )
    response = await coordinator.async_print(job)
    if seed is None and response.get("quote_index") is not None:
        coordinator.store.remember("cryptogram", response["quote_index"])
    if limited:
        coordinator.limiter.record(
            response["length_mm"], coordinator.kid_profile(profile).id
        )
        coordinator.async_update_listeners()
    return response


async def async_preview_type(
    hass: HomeAssistant,
    coordinator: TinyPressCoordinator,
    kind: PrintType,
    *,
    profile: str | None = None,
    difficulty: str | None = None,
    seed: int | None = None,
) -> dict[str, Any]:
    """Render a print without printing it. Pass the returned seed to ``print``."""
    seed = jobs.new_seed() if seed is None else seed
    job = await async_build_job(
        hass,
        coordinator,
        kind,
        profile=profile,
        difficulty=difficulty,
        seed=seed,
    )
    return {**await coordinator.async_preview(job), "seed": seed}


async def _is_admin(hass: HomeAssistant, call: ServiceCall) -> bool:
    if not call.context.user_id:
        return False
    user = await hass.auth.async_get_user(call.context.user_id)
    return bool(user and user.is_admin)


async def async_check_answers(
    coordinator: TinyPressCoordinator,
    print_id: str,
    *,
    kid: Profile | None = None,
    kid_mode: bool = False,
) -> dict[str, Any]:
    """Show a puzzle's answer key on screen (no paper), found by its code.

    In kid mode (a kid's own login, or a kid-mode card) only kid puzzles
    count, a logged-in kid sees only their own, and the answers unlock a
    while after printing (Kid-mode limits → minutes before answers), so a
    kid can't peek straight away. Parents can check any code at any time.
    """
    entry = coordinator.store.find_answer(print_id)
    if entry is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_answers",
            translation_placeholders={"print_id": print_id},
        )
    if kid_mode:
        mine = kid is None or entry.get("profile") in (None, kid.name)
        if entry["type"] not in KID_TYPES or not mine:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="answers_not_yours",
                translation_placeholders={"print_id": entry["print_id"]},
            )
        wait = int(
            coordinator.config_entry.options.get(
                CONF_ANSWER_WAIT, LIMIT_DEFAULTS[CONF_ANSWER_WAIT]
            )
        )
        printed = dt_util.parse_datetime(str(entry.get("printed_at") or ""))
        if printed is not None and wait:
            left = printed + timedelta(minutes=wait) - dt_util.utcnow()
            if left.total_seconds() > 0:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="answers_too_soon",
                    translation_placeholders={
                        "minutes": str(max(1, math.ceil(left.total_seconds() / 60)))
                    },
                )
    preview = await coordinator.async_preview(partial(jobs.answer_job, entry))
    return {
        "print_id": entry["print_id"],
        "type": entry["type"],
        "image": preview["image"],
    }


async def caller_rules(
    hass: HomeAssistant, call: ServiceCall, coordinator: TinyPressCoordinator
) -> tuple[str | None, bool]:
    """Return the profile and ignore-limits flag to use, given who's calling.

    - A kid's own Home Assistant user always prints as that kid, and kid-mode
      limits always apply (they can't pick another profile or skip limits).
    - Admins and adults linked to a profile never count against limits.
    - Anyone else (automations, voice, shared accounts) works as before.
    """
    profile = call.data.get(ATTR_PROFILE)
    ignore = bool(call.data.get(ATTR_IGNORE_LIMITS))
    user_id = call.context.user_id
    if not user_id:
        return profile, ignore
    user = await hass.auth.async_get_user(user_id)
    admin = bool(user and user.is_admin)
    linked = linked_profile(coordinator, user_id)
    if linked is not None and linked.kind == KID and not admin:
        return linked.id, False
    if admin or (linked is not None and linked.kind == ADULT):
        ignore = True
    if profile is None and linked is not None:
        profile = linked.id
    return profile, ignore


def linked_profile(
    coordinator: TinyPressCoordinator, user_id: str | None
) -> Profile | None:
    """Find the profile linked to a Home Assistant user, if any."""
    if not user_id:
        return None
    return next(
        (
            p
            for p in load_profiles(dict(coordinator.config_entry.options))
            if p.ha_user == user_id
        ),
        None,
    )


def _coordinator(hass: HomeAssistant, call: ServiceCall) -> TinyPressCoordinator:
    entries: list[TinyPressConfigEntry] = [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.state is ConfigEntryState.LOADED
    ]
    wanted = call.data.get(ATTR_CONFIG_ENTRY_ID)
    if wanted:
        entries = [e for e in entries if e.entry_id == wanted]
        if not entries:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="entry_not_found"
            )
    if not entries:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="not_loaded"
        )
    if len(entries) > 1:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="choose_printer"
        )
    return entries[0].runtime_data


MAX_PICTURE_PX = 1600  # big photos are shrunk first: ASCII needs few pixels


def _load_picture(data: bytes | Path) -> Image.Image:
    """Open a picture (executor), shrunk to a workable size."""
    with Image.open(io.BytesIO(data) if isinstance(data, bytes) else data) as img:
        img.load()
        picture = img.convert("RGB")
    picture.thumbnail((MAX_PICTURE_PX, MAX_PICTURE_PX))
    return picture


async def async_camera_snapshot(hass: HomeAssistant, entity_id: str) -> bytes:
    """Return a still image from a camera entity."""
    from homeassistant.components.camera import async_get_image  # noqa: PLC0415

    return (await async_get_image(hass, entity_id)).content


async def async_ascii_source(
    hass: HomeAssistant, data: dict[str, Any]
) -> Image.Image | str:
    """Get the picture for an ASCII art print: a file, a camera or a bundled one."""
    if name := data.get(ATTR_PICTURE):
        key = str(name).strip().lower().replace(" ", "_")
        if key not in observances.picture_names():
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="picture_not_found",
                translation_placeholders={
                    "name": str(name),
                    "names": ", ".join(observances.picture_names()),
                },
            )
        return key
    if camera := data.get(ATTR_CAMERA):
        try:
            content = await async_camera_snapshot(hass, camera)
        except HomeAssistantError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="camera_failed",
                translation_placeholders={"camera": camera},
            ) from err
        return await hass.async_add_executor_job(_load_picture, content)
    path = await hass.async_add_executor_job(resolve_image_path, hass, data[ATTR_PATH])
    return await hass.async_add_executor_job(_load_picture, path)


def resolve_image_path(hass: HomeAssistant, raw: str) -> Path:
    """Allow only files under /media (media dirs) or /config/www."""
    path = Path(raw)
    if not path.is_absolute():
        path = Path(hass.config.path(raw))
    path = path.resolve()
    roots = [Path(hass.config.path("www")).resolve()]
    roots += [Path(p).resolve() for p in hass.config.media_dirs.values()]
    if not any(path.is_relative_to(root) for root in roots) or (
        not hass.config.is_allowed_path(str(path))
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="path_not_allowed",
            translation_placeholders={"path": raw},
        )
    if path.suffix.lower() not in IMAGE_SUFFIXES or not path.is_file():
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="image_not_found",
            translation_placeholders={"path": raw},
        )
    return path


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register all actions."""

    async def _rules(
        call: ServiceCall, coordinator: TinyPressCoordinator
    ) -> tuple[str | None, bool]:
        profile, ignore = await caller_rules(hass, call, coordinator)
        return profile, ignore or (
            coordinator.limiter.admins_skip and await _is_admin(hass, call)
        )

    def _recipe_options(call: ServiceCall) -> dict[str, Any]:
        return {
            "servings": call.data.get(ATTR_SERVINGS),
            "include_steps": call.data.get(ATTR_INCLUDE_STEPS, True),
            "qr": call.data.get(ATTR_QR, True),
        }

    async def handle_print(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        if call.data[ATTR_TYPE] == PrintType.RECIPE and ATTR_RECIPE in call.data:
            return await async_print_recipe(
                hass, coordinator, call.data[ATTR_RECIPE], **_recipe_options(call)
            )
        profile, ignore = await _rules(call, coordinator)
        return await async_print_type(
            hass,
            coordinator,
            PrintType(call.data[ATTR_TYPE]),
            profile=profile,
            difficulty=call.data.get(ATTR_DIFFICULTY),
            seed=call.data.get(ATTR_SEED),
            ignore_limits=ignore,
        )

    async def handle_preview(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        if call.data[ATTR_TYPE] == PrintType.RECIPE and ATTR_RECIPE in call.data:
            # Recipes never count toward kid-mode limits, previews even less.
            return await async_preview_recipe(
                hass, coordinator, call.data[ATTR_RECIPE], **_recipe_options(call)
            )
        profile, _ignore = await caller_rules(hass, call, coordinator)
        return await async_preview_type(
            hass,
            coordinator,
            PrintType(call.data[ATTR_TYPE]),
            profile=profile,
            difficulty=call.data.get(ATTR_DIFFICULTY),
            seed=call.data.get(ATTR_SEED),
        )

    async def handle_print_story(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        profile, ignore = await _rules(call, coordinator)
        return await async_story(
            hass,
            coordinator,
            profile=profile,
            topic=call.data.get("topic"),
            length=call.data.get("length"),
            mode=call.data["mode"],
            ignore_limits=ignore,
        )

    async def handle_continue_story(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        profile, ignore = await _rules(call, coordinator)
        return await async_story(
            hass,
            coordinator,
            profile=profile,
            length=call.data.get("length"),
            continuing=True,
            choice=call.data.get("choice"),
            final=call.data["final"],
            ignore_limits=ignore,
        )

    async def handle_morning(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        linked = linked_profile(coordinator, call.context.user_id)
        kid_user = linked is not None and linked.kind == KID
        if kid_user and await _is_admin(hass, call):
            kid_user = False
        return await async_morning_slip(
            hass,
            coordinator,
            kid_mode=call.data["kid_mode"] or kid_user,
            kid=linked.id if kid_user and linked else None,
        )

    async def handle_history(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        now = dt_util.utcnow()
        end = call.data.get("end")
        end = (
            dt_util.as_utc(dt_util.as_local(end) if end.tzinfo is None else end)
            if end
            else now
        )
        start = call.data.get("start")
        if start is not None:
            start = dt_util.as_utc(
                dt_util.as_local(start) if start.tzinfo is None else start
            )
        elif "days" in call.data:
            start = end - timedelta(days=call.data["days"])
        else:
            start = end - timedelta(hours=call.data.get("hours", 24))
        if start >= end:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="history_bad_period"
            )
        return await async_print_history(
            hass,
            coordinator,
            call.data["entity_id"],
            start=start,
            end=end,
            style=call.data["style"],
            tall=call.data["tall"],
            grid=call.data["grid"],
            title=call.data.get("title"),
        )

    async def handle_print_feed(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        return await async_print_feed(
            hass,
            coordinator,
            call.data.get("feed"),
            call.data.get("items"),
            call.data["qr"],
        )

    async def handle_print_answers(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        entry = coordinator.store.find_answer(call.data.get(ATTR_PRINT_ID))
        if entry is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_answers",
                translation_placeholders={
                    "print_id": call.data.get(ATTR_PRINT_ID) or "-"
                },
            )
        return await coordinator.async_print(partial(jobs.answer_job, entry))

    async def handle_print_text(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        job = jobs.text_job(
            call.data[ATTR_TEXT], call.data.get(ATTR_TITLE), call.data[ATTR_SIZE]
        )
        return await coordinator.async_print(job)

    async def handle_print_image(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        path = await hass.async_add_executor_job(
            resolve_image_path, hass, call.data[ATTR_PATH]
        )
        return await coordinator.async_print(jobs.image_job(path))

    async def handle_print_ascii(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        source = await async_ascii_source(hass, call.data)
        job = jobs.ascii_art_job(
            source, call.data.get(ATTR_TITLE), call.data[ATTR_STYLE]
        )
        return await coordinator.async_print(job)

    async def handle_print_recipe(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        return await async_print_recipe(
            hass, coordinator, call.data[ATTR_RECIPE], **_recipe_options(call)
        )

    async def handle_search_recipes(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        hits = await async_search(
            hass, coordinator, call.data["query"], call.data["limit"]
        )
        return {
            "recipes": [
                {"id": h.id, "name": h.name, "servings": h.servings} for h in hits
            ]
        }

    async def handle_check_answers(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        linked = linked_profile(coordinator, call.context.user_id)
        kid_user = linked is not None and linked.kind == KID
        if kid_user and await _is_admin(hass, call):
            kid_user = False
        return await async_check_answers(
            coordinator,
            call.data[ATTR_PRINT_ID],
            kid=linked if kid_user else None,
            kid_mode=call.data["kid_mode"] or kid_user,
        )

    hass.services.async_register(
        DOMAIN,
        SERVICE_PREVIEW,
        handle_preview,
        schema=PREVIEW_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "search_recipes",
        handle_search_recipes,
        schema=SEARCH_RECIPES_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "check_answers",
        handle_check_answers,
        schema=CHECK_ANSWERS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    for name, handler, schema in (
        (SERVICE_PRINT, handle_print, PRINT_SCHEMA),
        (SERVICE_PRINT_ANSWERS, handle_print_answers, PRINT_ANSWERS_SCHEMA),
        ("print_story", handle_print_story, PRINT_STORY_SCHEMA),
        ("continue_story", handle_continue_story, CONTINUE_STORY_SCHEMA),
        ("print_morning_slip", handle_morning, MORNING_SCHEMA),
        ("print_history", handle_history, HISTORY_SCHEMA),
        ("print_feed", handle_print_feed, PRINT_FEED_SCHEMA),
        (SERVICE_PRINT_TEXT, handle_print_text, PRINT_TEXT_SCHEMA),
        (SERVICE_PRINT_IMAGE, handle_print_image, PRINT_IMAGE_SCHEMA),
        ("print_ascii_art", handle_print_ascii, PRINT_ASCII_SCHEMA),
        ("print_recipe", handle_print_recipe, PRINT_RECIPE_SCHEMA),
    ):
        hass.services.async_register(
            DOMAIN,
            name,
            handler,
            schema=schema,
            supports_response=SupportsResponse.OPTIONAL,
        )
