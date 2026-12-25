"""Per-person slips: rotation, segments, plans and the action."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
import random
from types import SimpleNamespace
from unittest.mock import patch

from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from PIL import Image, ImageOps
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tiny_press import segments
from custom_components.tiny_press.const import DOMAIN
from custom_components.tiny_press.generators.data import load_json
from custom_components.tiny_press.generators.day_weather import (
    Hour,
    falling,
    feels_like,
    notes,
)
from custom_components.tiny_press.generators.morning import Quote, build_events
from custom_components.tiny_press.generators.rotation import (
    EPOCH,
    Rotating,
    draw,
    pool_index,
)
from custom_components.tiny_press.render import greeting_art, slip_layout
from custom_components.tiny_press.render.canvas import MARGIN, Canvas, font
from custom_components.tiny_press.slips import (
    Block,
    Footer,
    SlipContext,
    SlipPlan,
    arrange,
    async_register,
)

from .fake_printer import FakePrinter

TABLE = (
    Rotating("a", 4),
    Rotating("b", 2, cooldown=3),
    Rotating("c", 1, cooldown=2),
    Rotating("d", 1, weekend=0),
    Rotating("e", 1),
)
DAYS = [EPOCH + timedelta(days=i) for i in range(200)]
OPTIONS = {
    "profiles": [
        {"id": "rosie", "kind": "kid", "name": "Rosie", "grade": "2"},
        {"id": "max", "kind": "adult", "name": "Max"},
    ]
}


def test_draw_repeats_for_the_same_day_and_differs_by_person() -> None:
    day = date(2026, 12, 22)
    assert draw(TABLE, "rosie", day, 2) == draw(TABLE, "rosie", day, 2)
    mine = [draw(TABLE, "rosie", d, 2).picked for d in DAYS]
    assert mine != [draw(TABLE, "max", d, 2).picked for d in DAYS]


def test_draw_keeps_cooldowns_weights_and_weekends() -> None:
    last: dict[str, date] = {}
    seen: Counter[str] = Counter()
    cooldowns = {r.key: r.cooldown for r in TABLE}
    for day in DAYS:
        today = draw(TABLE, "rosie", day, 1, 2)
        assert len(today.picked) == (2 if day.weekday() >= 5 else 1)
        # Counts every pick, and backups that may have stood in for one.
        assert all(today.turns[k] >= v for k, v in seen.items())
        for key in today.picked:
            if key in last:
                assert (day - last[key]).days >= cooldowns[key]
            last[key] = day
            seen[key] += 1
        if day.weekday() >= 5:
            assert "d" not in today.picked
    assert seen["a"] > seen["b"] > seen["d"]


def test_first_segments_lead_and_are_never_backups() -> None:
    table = (*TABLE, Rotating("quiz", 2, cooldown=2, first=True))
    draws = [draw(table, "rosie", d, 2) for d in DAYS]
    assert any("quiz" in d.picked for d in draws)
    for today in draws:
        assert "quiz" not in today.picked[1:]
        assert "quiz" not in today.backups


def test_draw_before_the_epoch_and_with_nothing_to_draw() -> None:
    assert len(draw(TABLE, "rosie", EPOCH - timedelta(days=9), 2).picked) == 2
    assert draw((), "rosie", EPOCH, 2).picked == ()


def test_pool_index_repeats_nothing_until_the_pool_runs_out() -> None:
    for start in range(20):  # any stretch, also across a round
        found = {pool_index(7, start + i, "x") for i in range(7)}
        assert found == set(range(7))


@pytest.mark.parametrize(
    ("warm", "cold", "sky", "has", "hasnt"),
    [
        (15, -5, "snowy", "\U0001f9e4\U0001f97e", "\u2602\U0001fa73"),
        (50, 40, "rainy", "\U0001f9e5\u2602", "\U0001f9e4"),
        (85, 68, "sunny", "\U0001fa73\U0001f9e2", "\U0001f9e5"),
        (68, 41, "cloudy", "\U0001f455\U0001f9e5", "\U0001f9e4"),
    ],
)
def test_clothes_follow_the_weather(
    warm: int, cold: int, sky: str, has: str, hasnt: str
) -> None:
    found = segments.clothes_for(warm, cold, sky)
    assert set(has) <= set(found)
    assert not set(hasnt) & set(found)


def test_coloring_pictures_near_a_holiday() -> None:
    assert "\U0001f384" in segments.coloring_pool(date(2026, 12, 22))
    assert segments.coloring_pool(date(2026, 10, 31)) == "\U0001f383"
    assert segments.coloring_pool(date(2026, 5, 1)) == segments.COLORING


def test_every_picture_is_in_the_bundled_font() -> None:
    glyphs = set(segments.COLORING + segments.COUNTING) | {g for g, _ in segments.MOVES}
    glyphs |= {g for *_when, pool in segments.COLORING_SEASONS for g in pool}
    glyphs |= {g for trip in segments.TRIPS for g in trip}
    glyphs |= set(slip_layout.SKY.values()) | {"\U0001f382"}
    for warm in range(-20, 110, 5):
        for sky in ("snowy", "rainy", "sunny"):
            glyphs |= set(segments.clothes_for(warm, warm - 20, sky))
    missing = slip_layout.pictogram("\U0001f9ff", 60).tobytes()  # not in the subset
    for glyph in glyphs:
        img = slip_layout.pictogram(glyph, 60)
        assert max(img.size) <= 62, glyph
        assert img.tobytes() != missing, glyph


def test_printable_drops_emoji() -> None:
    assert slip_layout.printable("\U0001f963 Pack breakfast") == "Pack breakfast"
    assert slip_layout.printable("Caf\u00e9 \u00b7 9\u00bd \u2013 fun!") == (
        "Caf\u00e9 \u00b7 9\u00bd \u2013 fun!"
    )


def test_midnight_to_midnight_event_is_all_day() -> None:
    raw = {
        "calendar.x": [
            {
                "summary": "Pack lunch",
                "start": "2026-12-22T00:00:00-06:00",
                "end": "2026-12-23T00:00:00-06:00",
            }
        ]
    }
    events, _more = build_events(raw, date(2026, 12, 22), lambda d: d)
    assert [(e.when, e.all_day) for e in events] == [("All day", True)]


@pytest.mark.parametrize("width", [576, 420])
async def test_segments_draw_on_both_papers(hass: HomeAssistant, width: int) -> None:
    from custom_components.tiny_press.profiles import Profile

    kid = Profile(id="rosie", kind="kid", name="Rosie", grade="2")
    for key in (
        "header",
        "joke",
        "fact",
        "trivia",
        "maze",
        "word_search",
        "mini_sudoku",
        "crossword",
        "coloring",
        "counting",
        "move",
        "sticker",
        "connect_dots",
        "trace",
        "odd_one_out",
        "pattern",
        "hollow_name",
    ):
        ctx = SlipContext(
            hass,
            SimpleNamespace(width=width, config_entry=SimpleNamespace(options={})),
            kid,
            date(2026, 12, 22),
            key,
            {},
            3,
            draw((), "rosie", EPOCH, 0),
        )
        block = await segments.SEGMENTS[key](ctx)
        canvas = Canvas(width)
        block.draw(canvas)
        assert canvas.height > 40, key
        for answer in block.answers:
            assert len(answer["print_id"]) == 4


async def _setup(
    hass: HomeAssistant, entry: MockConfigEntry, plans: dict[str, SlipPlan]
) -> None:
    hass.config_entries.async_update_entry(entry, options=OPTIONS)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    async_register(hass, plans=plans)


async def _call(hass: HomeAssistant, action: str, **data: str) -> dict:
    return await hass.services.async_call(
        DOMAIN, action, data, blocking=True, return_response=True
    )


async def test_preview_and_print_match(
    hass: HomeAssistant, config_entry: MockConfigEntry, printer: FakePrinter
) -> None:
    plan = SlipPlan(
        fixed=("header", "weather"),  # no weather entity: just left out
        rotating=(Rotating("joke", 1), Rotating("maze", 1), Rotating("fact", 1)),
        slots=2,
    )
    await _setup(hass, config_entry, {"Rosie": plan})
    preview = await _call(hass, "preview", type="person_slip", profile="rosie")
    assert preview["profile"] == "Rosie"
    assert len(preview["segments"]) == 2
    assert printer.jobs == []
    await hass.async_block_till_done()
    assert hass.states.get("image.tiny_press_rosie_preview").state != "unknown"

    printed = await _call(hass, "print", type="person_slip", profile="Rosie")
    await hass.async_block_till_done()
    assert printed["segments"] == preview["segments"]
    assert printed["length_mm"] == preview["length_mm"]
    assert len(printer.jobs) == 1


async def test_broken_empty_and_long_segments_are_swapped(
    hass: HomeAssistant, config_entry: MockConfigEntry, printer: FakePrinter
) -> None:
    async def broken(ctx: SlipContext) -> Block:
        raise RuntimeError("no network")

    async def empty(ctx: SlipContext) -> None:
        return None

    async def long(ctx: SlipContext) -> Block:
        return Block(lambda canvas: canvas.space(5000))

    plan = SlipPlan(
        fixed=("header",),
        rotating=(
            Rotating("broken", 1e9),
            Rotating("empty", 1e9),
            Rotating("missing", 1e9),
            Rotating("joke", 1e6),
            Rotating("long", 1e3),
            Rotating("fact", 1e-3),
        ),
        slots=2,
    )
    await _setup(hass, config_entry, {"Max": plan})
    async_register(hass, {"broken": broken, "empty": empty, "long": long})
    preview = await _call(hass, "preview", type="person_slip", profile="Max")
    assert preview["segments"] == ["joke", "fact"]
    assert preview["length_mm"] <= plan.max_mm


async def test_no_plan_is_a_clear_error(
    hass: HomeAssistant, config_entry: MockConfigEntry, printer: FakePrinter
) -> None:
    await _setup(hass, config_entry, {})
    for data in ({}, {"profile": "Rosie"}, {"profile": "Nobody"}):
        with pytest.raises(ServiceValidationError, match="no slip set up"):
            await _call(hass, "preview", type="person_slip", **data)


async def test_calendar_todo_and_birthday_segments(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    printer: FakePrinter,
    freezer,
) -> None:
    freezer.move_to("2026-12-22T15:00:00+00:00")
    await hass.config.async_set_time_zone("America/Chicago")
    hass.states.async_set("calendar.fun", "off")
    hass.states.async_set("todo.jobs", "1")

    async def get_events(call) -> dict:
        events = [
            {"start": "2026-12-22", "summary": "Ann Smith's birthday"},
            {"start": "2026-12-24", "summary": "Bob Smith's birthday"},
            {"start": "2026-12-24", "summary": "Cy Jones's birthday"},
            {"start": "2026-12-22", "summary": "Pack LUNCH"},
            {"start": "2026-12-22T17:00:00-06:00", "summary": "Swimming"},
            {"start": "2026-12-27T17:00:00-06:00", "summary": "Book club"},
        ]
        end = call.data["end_date_time"]
        return {"calendar.fun": {"events": [e for e in events if e["start"] <= end]}}

    async def get_items(call) -> dict:
        return {"todo.jobs": {"items": [{"summary": "Feed the cat"}]}}

    only = SupportsResponse.ONLY
    hass.services.async_register(
        "calendar", "get_events", get_events, supports_response=only
    )
    hass.services.async_register("todo", "get_items", get_items, supports_response=only)
    drawn: list[tuple] = []
    calendars = {"calendars": ["calendar.fun", "calendar.gone"]}
    plan = SlipPlan(
        fixed=("events", "jobs", "countdown", "birthday"),
        settings={
            "events": {**calendars, "skip": ["pack lunch"]},
            "jobs": {
                "weekly": {1: ["Make the bed"]},
                "calendar": [
                    ("calendar.fun", "LUNCH", "Water the plants"),
                    ("calendar.fun", "recycling", "Not today"),
                    ("calendar.gone", "lunch", "Nor this"),
                ],
                "todos": ["todo.jobs"],
            },
            "countdown": {**calendars, "match": "book club"},
            "birthday": {**calendars, "match": ["Smith"], "days": 7},
        },
    )
    with pytest.MonkeyPatch.context() as patch:
        for name in ("event_list", "checklist", "countdown", "birthday"):

            def spy(canvas, _name=name, **kwargs) -> None:
                drawn.append((_name, kwargs))
                canvas.space(10)

            patch.setattr(slip_layout, name, spy)
        await _setup(hass, config_entry, {"Rosie": plan})
        await _call(hass, "preview", type="person_slip", profile="Rosie")
    found = dict(drawn)
    assert found["event_list"]["rows"] == [
        ("", "Ann Smith's birthday"),
        ("5:00 PM", "Swimming"),
    ]
    assert found["checklist"]["items"] == [
        "Make the bed",
        "Water the plants",
        "Feed the cat",
    ]
    assert found["countdown"]["days"] == 5
    assert found["birthday"]["today"] == ["Ann Smith"]
    assert found["birthday"]["coming"] == [(date(2026, 12, 24), "Bob Smith")]


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("Ann Smith's birthday", "Ann Smith"),
        ("Chris\u2019 Birthday", "Chris"),
        ("Happy birthday!", None),
        ("Ann and Bob's anniversary", None),
    ],
)
def test_birthday_names(title: str, name: str | None) -> None:
    assert segments.birthday_name(title) == name


async def _birthday_mentions(
    hass: HomeAssistant, birthdays: dict[str, date], **settings
) -> dict[str, list[int]]:
    """Return how many days ahead a slip a day mentions each birthday."""
    hass.states.async_set("calendar.fun", "off")

    async def get_events(call) -> dict:
        first, last = (
            date.fromisoformat(call.data[key][:10])
            for key in ("start_date_time", "end_date_time")
        )
        events = [
            {"start": when.isoformat(), "summary": f"{name}'s birthday"}
            for name, when in birthdays.items()
            if first <= when <= last
        ]
        return {"calendar.fun": {"events": events}}

    hass.services.async_register(
        "calendar", "get_events", get_events, supports_response=SupportsResponse.ONLY
    )
    seen: dict[str, list[int]] = {name: [] for name in birthdays}
    first = min(birthdays.values()) - timedelta(days=20)
    for number in range((max(birthdays.values()) - first).days + 2):
        day = first + timedelta(days=number)
        ctx = SimpleNamespace(
            hass=hass, day=day, settings={"calendars": ["calendar.fun"], **settings}
        )
        if (block := await segments.birthday(ctx)) is None:
            continue
        shown = block.draw.keywords
        for name in [*shown["today"], *(name for _when, name in shown["coming"])]:
            seen[name].append((birthdays[name] - day).days)
    return seen


async def test_a_birthday_is_mentioned_three_times(hass: HomeAssistant) -> None:
    one = {"Ann": date(2027, 1, 5)}
    assert await _birthday_mentions(hass, one, early=10, flex=3) == {"Ann": [10, 1, 0]}
    assert await _birthday_mentions(hass, one, early=7) == {"Ann": [7, 1, 0]}
    # Without "early", every day, as always.
    assert await _birthday_mentions(hass, one, days=3) == {"Ann": [3, 2, 1, 0]}


async def test_the_first_mention_moves_to_a_better_day(hass: HomeAssistant) -> None:
    # Ann's birthday alone is no reason to move Bob's.
    pair = {"Ann": date(2027, 3, 12), "Bob": date(2027, 3, 22)}
    seen = await _birthday_mentions(hass, pair, early=10, flex=3)
    assert seen == {"Ann": [10, 1, 0], "Bob": [10, 1, 0]}
    # Three on the 12th, 10 days ahead: too crowded, and so is the day before.
    crowd = {name: date(2027, 3, 12) for name in ("Ann", "Cy", "Di")}
    seen = await _birthday_mentions(
        hass, {**crowd, "Bob": date(2027, 3, 22)}, early=10, flex=3
    )
    assert seen["Bob"] == [9, 1, 0]


async def test_every_birthday_of_a_full_calendar_is_mentioned(
    hass: HomeAssistant,
) -> None:
    rng = random.Random(4)
    everyone = {
        f"P{n}": date(2027, 1, 1) + timedelta(days=rng.randrange(365))
        for n in range(120)
    }
    seen = await _birthday_mentions(hass, everyone, early=10, flex=3)
    for ahead in seen.values():
        assert len(ahead) == 3 and 7 <= ahead[0] <= 13 and ahead[1:] == [1, 0]


def test_every_greeting_can_be_printed() -> None:
    face = font("sans", 40, True)
    missing = bytes(face.getmask("\uffff"))
    greetings = load_json("greetings.json")
    assert len({g["text"] for g in greetings}) == len(greetings)
    for greeting in greetings:
        for letter in set(greeting["text"] + greeting["note"]) - {" "}:
            assert bytes(face.getmask(letter)) != missing, (greeting, letter)
        # one line, next to its picture
        assert font("sans", 18, False).getlength(greeting["note"]) <= 450, greeting


def test_every_greeting_has_a_picture_and_checked_facts() -> None:
    greetings = load_json("greetings.json")
    assert sorted(g["art"] for g in greetings) == sorted(greeting_art.ART)
    for greeting in greetings:
        assert greeting["facts"]
        for fact in greeting["facts"]:
            assert fact["source"].startswith("https://")
            assert slip_layout._light(18).getlength(fact["text"]) <= 433, fact


@pytest.mark.parametrize("name", sorted(greeting_art.ART))
def test_greeting_pictures_keep_their_proportions(name: str) -> None:
    for height in (110, 140, 156, 190):
        drawn = greeting_art.picture(name, height)
        assert drawn.height == height
        assert drawn.width <= greeting_art.WIDEST
        assert drawn.getextrema() == (0, 255)
    # Shapes only grow evenly: a pattern keeps its width, a picture gets wider.
    wide = greeting_art.picture(name, 156).width
    # A bit less than its full size when it keeps some air below.
    full = round(greeting_art.WIDE * 156 / 140)
    assert wide == greeting_art.WIDE or full - greeting_art.AIR <= wide <= full


@pytest.mark.parametrize("name", ["welsh", "anchor", "maori", "swahili", "roman"])
def test_things_stay_off_the_line_below(name: str) -> None:
    for height in (110, 140, 156, 190):
        drawn = greeting_art.picture(name, height)
        air = drawn.crop((0, height - 5, drawn.width, height))
        assert air.getextrema() == (255, 255)


def _greeted(style: str = "greeting") -> Canvas:
    greeting = load_json("greetings.json")[0]
    canvas = Canvas(576)
    day = date(2026, 12, 23)
    slip_layout.header(canvas, "Ann", day, greeting, style=style, fact="A fact.")
    return canvas


def _right_edge(canvas: Canvas) -> list[bool]:
    """Tell for each row whether there's ink where only the picture goes."""
    image = canvas.render()[0].convert("L").crop((475, 0, 568, canvas.height))
    return [
        image.crop((0, y, 93, y + 1)).getextrema()[0] == 0 for y in range(image.height)
    ]


@pytest.mark.parametrize("style", ["greeting", "name"])
def test_greeting_picture_reaches_the_next_heading(style: str) -> None:
    canvas = _greeted(style)
    alone = canvas.height
    slip_layout.section(canvas)
    slip_layout.heading(canvas, "Weather")
    line = canvas.height - round(22 * 1.34) // 2 - 1
    rows = _right_edge(canvas)
    assert any(rows[alone:line])
    assert not any(rows[line + 2 :])
    assert canvas.beside is None


def test_greeting_picture_stays_out_of_other_things() -> None:
    long = _greeted()
    alone = long.height
    slip_layout.section(long)
    slip_layout.heading(long, "A heading with a lot of words up to the edge", None)
    assert long.height == alone + 24 + long.blocks[-1].height
    assert not any(_right_edge(long)[alone : alone + 24])

    other = _greeted()
    slip_layout.section(other)
    slip_layout.paragraph(other, [("Something else", False)], 22)
    slip_layout.heading(other, "Weather")
    assert not any(_right_edge(other)[alone : other.height - 29])


def test_text_after_a_title_stays_on_the_paper() -> None:
    img, end = slip_layout.rich_text(
        200, [("Title ", True), ("some words and a verylongwordthatneverfits", False)]
    )
    assert img.width == 200
    assert 0 < end <= 200


def test_answers_print_upside_down() -> None:
    told = (("Joke", "Because"), ("Trivia", "42"))
    plain, turned = Canvas(576), Canvas(576)
    for label, answer in told:
        slip_layout.paragraph(plain, [(f"{label}: ", True), (answer, False)], 20)
    slip_layout.upside_down(turned, told)
    right_way = plain.render()[0].convert("L")
    page = turned.render()[0].convert("L").rotate(180)
    assert page.crop((0, 0, 576, right_way.height)).tobytes() == right_way.tobytes()


def test_dots_stay_on_the_grid() -> None:
    for name, points, _extras in segments.DOTS:
        assert 4 <= len(points) <= 10, name
        assert all(0 <= n <= 100 for point in points for n in point), name


def test_pictogram_is_line_art() -> None:
    img = slip_layout.pictogram("\U0001f436", 200)
    assert isinstance(img, Image.Image)
    ink = sum(1 for p in img.tobytes() if p < 128) / (img.width * img.height)
    assert 0.05 < ink < 0.6


@pytest.mark.parametrize(
    ("temp", "wind", "humidity", "expected"),
    [
        (0, 15, None, -19),  # the National Weather Service's own tables
        (30, 10, None, 21),
        (40, 2, None, 40),  # too calm for wind chill
        (90, 5, 70, 105),
        (96, 5, 50, 108),
        (70, 20, 90, 70),
    ],
)
def test_feels_like(
    temp: float, wind: float, humidity: float | None, expected: float
) -> None:
    assert abs(feels_like(temp, wind, humidity) - expected) <= 1


def test_weather_notes_only_when_they_matter() -> None:
    mild = [Hour(h, 65, dew_point=45, humidity=40, wind=6, uv=2) for h in range(6, 22)]
    assert notes(mild) == []
    summer = [
        Hour(
            h,
            90,
            dew_point=72,
            humidity=60,
            wind=25 if h == 15 else 5,
            uv=9 - abs(h - 13),
        )
        for h in range(6, 22)
    ]
    assert dict(notes(summer)) == {
        "Dew point": "72\u00b0, very muggy",
        "UV": "9 at 1 PM, very high",
        "Wind": "25 mph at 3 PM",
    }


def test_falling() -> None:
    rain, snow = Hour(6, 40, 50, condition="rainy"), Hour(7, 30, 50, condition="snowy")
    assert falling([rain]) == "rain" and falling([snow]) == "snow"
    assert falling([rain, snow]) == "rain or snow"
    dry_snow = Hour(8, 30, 5, condition="snowy")
    assert falling([rain, dry_snow]) == "rain"


@pytest.mark.parametrize("width", [384, 576])
@pytest.mark.parametrize("rain", [0, 20, 100])
def test_day_chart_fits(width: int, rain: int) -> None:
    hours = [
        Hour(h, -20 + 8 * h, rain, wind=20, condition="rainy") for h in range(6, 22)
    ]
    canvas = Canvas(width)
    slip_layout.day_chart(canvas, hours, notes(hours))
    image, _cut = canvas.render()
    assert image.width == width
    edge = image.convert("L").crop((width - 2, 0, width, image.height))
    assert edge.getextrema()[0] > 200  # nothing runs off the paper


def test_rain_moves_up_under_the_curve() -> None:
    def height(rain: list[int]) -> int:
        canvas = Canvas(576)
        hours = [
            Hour(h, 50 - h, r, condition="rainy")
            for h, r in zip(range(6, 22), rain, strict=True)
        ]
        slip_layout.day_chart(canvas, hours, [])
        return canvas.height

    dry, early, late = [0] * 16, [40] * 4 + [0] * 12, [0] * 12 + [40] * 4
    # A falling curve leaves room under its start, but not under its end.
    assert height(dry) <= height(early) < height(late) < height([100] * 16)


async def test_last_segments_print_at_the_end(
    hass: HomeAssistant, config_entry: MockConfigEntry, printer: FakePrinter
) -> None:
    drawn: list[str] = []

    def named(name: str):
        async def segment(ctx: SlipContext) -> Block:
            return Block(lambda canvas: drawn.append(name))

        return segment

    plan = SlipPlan(
        fixed=("one",), rotating=(Rotating("two", 1),), slots=1, last=("three",)
    )
    await _setup(hass, config_entry, {"Rosie": plan})
    async_register(hass, {n: named(n) for n in ("one", "two", "three")})
    preview = await _call(hass, "preview", type="person_slip", profile="rosie")
    assert preview["segments"] == ["two"]
    assert drawn[-3:] == ["one", "two", "three"]


@pytest.mark.parametrize("width", [576, 420])
def test_headlines_have_their_code_in_front(width: int) -> None:
    import segno

    links = ["https://news.example.com/?p=134005", "https://news.example.com/?p=9"]
    canvas = Canvas(width)
    slip_layout.headlines(canvas, "News", [("A short headline", x) for x in links])
    first = canvas.blocks[-3].convert("L")
    matrix = segno.make_qr(links[0], error="l", boost_error=False).matrix
    assert first.height == len(matrix) * 3
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            assert (first.getpixel((MARGIN + x * 3 + 1, y * 3 + 1)) < 128) == bool(dark)
    # Without codes it's a plain list.
    plain = Canvas(width)
    slip_layout.headlines(plain, "News", [("A short headline", "")])
    assert 60 < plain.height < canvas.height


@pytest.mark.parametrize("width", [576, 420])
def test_heading_line_fills_the_row(width: int) -> None:
    canvas = Canvas(width)
    slip_layout.heading(canvas, "To do")
    img = canvas.blocks[0].convert("L")
    y = img.height // 2
    edge = width - MARGIN - 1
    assert any(img.getpixel((edge, y + d)) < 128 for d in (-2, -1, 0, 1))
    slip_layout.heading(canvas, "A very long title " * 6)  # wraps, no line needed
    assert canvas.blocks[1].height > 2 * img.height - 4


def test_light_text_is_lighter_and_on_the_same_line() -> None:
    def ink(weight: bool | str) -> tuple[int, int]:
        img = slip_layout.rich_text(560, [("Dec 15", weight)], 22)[0]
        img = img.point(lambda v: 0 if v < 128 else 255)
        return img.tobytes().count(0), img.point(lambda v: 255 - v).getbbox()[3]

    light, regular = ink(slip_layout.LIGHT), ink(False)
    assert light[0] < regular[0] * 0.85
    assert abs(light[1] - regular[1]) <= 1


def test_light_font_draws_what_the_regular_one_does() -> None:
    face, light = font("sans", 22), slip_layout._light(22)
    blank = [bytes(f.getmask("\uffff")) for f in (face, light)]
    greetings = "".join(g["note"] for g in load_json("greetings.json"))
    for ch in set(greetings + "\u2014\u00b7\u201c\u201d\u00e9\u00f1") - {" "}:
        if bytes(face.getmask(ch)) != blank[0]:
            assert bytes(light.getmask(ch)) != blank[1], ch


def test_a_job_can_be_for_some_weekdays() -> None:
    tuesday = date(2026, 12, 22)
    assert segments.job_on("Feed the cat", tuesday) == "Feed the cat"
    assert segments.job_on("Note: bring a coat", tuesday) == "Note: bring a coat"
    for text in ("Tuesday: Laundry", "tuesdays: Laundry", "Mon, Tue and Fri: Laundry"):
        assert segments.job_on(text, tuesday) == "Laundry"
        assert segments.job_on(text, date(2026, 12, 24)) is None


def test_every_icon_can_be_printed() -> None:
    blank = slip_layout.Image.new("L", (28, 28), 255).tobytes()
    drawn = {name: slip_layout._icon(name).tobytes() for name in slip_layout.ICONS}
    assert blank not in drawn.values() and len(set(drawn.values())) == len(drawn)


def test_every_occasion_has_a_picture() -> None:
    assert set(slip_layout.OCCASIONS.values()) <= set(slip_layout.ICONS)
    canvas = Canvas(576)
    slip_layout.holiday(canvas, "Christmas Eve", "Today is Christmas Eve.")
    alone = canvas.render()[0].height
    canvas = Canvas(576)
    slip_layout.holiday(canvas, "Halloween", "Costumes and carved pumpkins. " * 6)
    assert canvas.render()[0].height > alone


def test_heading_aside_in_a_font_of_its_own() -> None:
    """A borrowed font stands on the heading's line, a normal space apart."""
    face = slip_layout.font("mono", 26)
    ends = [
        slip_layout.rich_text(560, [("Word", True), ("ab", face), *more], 22)[1]
        for more in ([], [("cd", False)])
    ]
    plain = slip_layout.font("sans", 22)
    assert ends[1] - ends[0] == plain.getlength(" ") + plain.getlength("cd")
    canvas = Canvas(576)
    slip_layout.heading(canvas, "Word", "chat", [("ab", face), ("cd", False)])
    assert canvas.height < 50  # one line


def test_quote_names_its_author_in_the_heading() -> None:
    """Only the book of a long one gets a line of its own."""

    def height(author: str) -> int:
        canvas = Canvas(576)
        slip_layout.quote(canvas, Quote("Hello.", author))
        return canvas.height

    short = height("")
    assert height("John Muir") == height("John Muir, Travels") == short
    small = slip_layout.rich_text(560, [("a", False)], slip_layout.SMALL)[0].height
    book = "The Story of My Boyhood and Youth (1913)"
    assert height(f"John Muir, {book}") == short + small


def test_a_box_lines_its_text_up_with_the_heading() -> None:
    canvas = Canvas(576)
    slip_layout.checklist(canvas, "Hi", ["Hi"], icon="todo")
    image = canvas.render()[0].convert("L")
    text = image.crop((slip_layout.MARGIN + slip_layout.ICON, 0, 100, image.height))
    rows = [
        next((x for x in range(text.width) if text.getpixel((x, y)) == 0), None)
        for y in range(text.height)
    ]
    first, second = rows[: len(rows) // 2 + 6], rows[len(rows) // 2 + 6 :]
    starts = [min(x for x in part if x is not None) for part in (first, second)]
    assert abs(starts[0] - starts[1]) <= 1


def test_the_wide_maze_has_a_matching_answer_key() -> None:
    from custom_components.tiny_press.generators import maze
    from custom_components.tiny_press.jobs import answer_job
    from custom_components.tiny_press.render import layout

    puzzle = maze.generate("medium", 7, wide=True)
    assert (puzzle.cols, puzzle.rows) == (18, 12)
    data = {**puzzle.answer(), "seed": 7, "difficulty": "medium", "wide": True}
    with patch.object(layout, "maze_page", wraps=layout.maze_page) as page:
        entry = {"print_id": "ABCD", "type": "maze", "answer": data}
        answer_job(entry).build(576)
    assert page.call_args.args[1] == puzzle


def test_clothes_sit_together_at_the_start() -> None:
    canvas = Canvas(576)
    slip_layout.wear(canvas, ("\U0001f9e5", "\U0001f9e3", "\U0001f9e4"), None)
    ink = ImageOps.invert(canvas.render()[0].convert("L"))
    left, _top, right, _bottom = ink.getbbox()
    assert left == MARGIN
    assert right < canvas.width * 0.65


def test_credits_end_the_slip_once() -> None:
    def height(*names: str) -> int:
        canvas = Canvas(576)
        slip_layout.credit_line(canvas, names)
        return canvas.render()[0].height

    assert height("NOAA") == height("NOAA", "NOAA") < height(*map(str, range(99)))


def test_clue_numbers_sit_under_the_arrow() -> None:
    from custom_components.tiny_press.generators import crossword

    puzzle = crossword.generate_small("medium", 3)
    column = ImageOps.invert(slip_layout._clues(puzzle, "down", 270))
    side = column.crop((0, 0, slip_layout.ICON + 2, column.height))
    line = slip_layout.rich_text(270, [("1", True)], slip_layout.BODY)[0].height
    middles = []
    for top in range(0, side.height - line + 1, line):
        if box := side.crop((0, top, side.width, top + line)).getbbox():
            middles.append((box[0] + box[2]) / 2)
    assert len(middles) >= 3
    assert max(middles) - min(middles) <= 1


def test_no_word_ends_a_text_alone() -> None:
    from custom_components.tiny_press.render.canvas import wrap

    face = font("sans", slip_layout.BODY, False)
    text = "There are more than 1,400 kinds of barnacles in the world."
    line = slip_layout.rich_text(560, [("a", False)], slip_layout.BODY)[0].height
    helped = 0
    for width in range(280, 561, 5):
        greedy = wrap(text, face, width)
        img, end = slip_layout.rich_text(width, [(text, False)], slip_layout.BODY)
        assert img.height == line * len(greedy)  # never more paper
        assert end > face.getlength("world.") + 10
        helped += greedy[-1] == "world."
    assert helped
    # With only two words there's nothing to move.
    word = "expialidocious."
    _img, end = slip_layout.rich_text(
        250, [(f"Supercalifragilistic {word}", False)], slip_layout.BODY
    )
    assert end == pytest.approx(face.getlength(word))


def test_a_clock_time_stays_on_one_line() -> None:
    face = font("sans", slip_layout.BODY, False)
    width = int(face.getlength("The concert is at 7")) + 2
    _img, end = slip_layout.rich_text(
        width, [("The concert is at 7 PM", False)], slip_layout.BODY
    )
    assert end == pytest.approx(face.getlength("at 7 PM"), abs=1)


def test_no_riddle_sits_right_above_its_answer() -> None:
    def block(name: str, mm: int, riddle: bool = False) -> tuple[Block, int]:
        told = ((name, "answer"),) if riddle else ()
        return Block(lambda canvas: None, told=told, credits=(name,)), mm * 8

    def order(fixed: list, rest: list) -> list[str]:
        return [found.credits[0] for found in arrange(fixed, rest)]

    head, news = block("head", 20), block("news", 40)
    joke, quiz = block("joke", 15, riddle=True), block("quiz", 15, riddle=True)
    maze, note = block("maze", 60), block("note", 10)
    # Riddles first, and otherwise the order they were picked in.
    assert order([head, news], [joke, maze, quiz]) == [
        "head", "news", "joke", "quiz", "maze",
    ]  # fmt: skip
    # Too little after them: the last fixed block moves down.
    assert order([head, news], [note, joke]) == ["head", "joke", "news", "note"]
    assert order([head, news], [joke]) == ["head", "joke", "news"]
    # The heading stays on top, and nothing moves without a riddle.
    assert order([head], [joke]) == ["head", "joke"]
    assert order([head, news], [note, maze]) == ["head", "news", "note", "maze"]
    # A footer that keeps them apart is enough.
    assert [b.credits[0] for b in arrange([head, news], [joke], 25 * 8)] == [
        "head", "news", "joke",
    ]  # fmt: skip


async def test_a_slip_can_draw_its_own_end(
    hass: HomeAssistant, config_entry: MockConfigEntry, printer: FakePrinter
) -> None:
    ends: list[tuple] = []

    async def riddle(ctx: SlipContext) -> Block:
        return Block(
            lambda canvas: canvas.space(80), told=(("Q", "A"),), credits=("X", "X")
        )

    async def footer(ctx: SlipContext) -> Footer:
        def paint(canvas: Canvas, told: tuple, sources: tuple) -> None:
            ends.append((told, sources))
            canvas.space(800)

        return paint

    async def broken(ctx: SlipContext) -> None:
        raise RuntimeError("no idea")

    async def tall(ctx: SlipContext) -> Block:
        return Block(lambda canvas: canvas.space(400))

    plan = SlipPlan(
        fixed=("riddle",), rotating=(Rotating("tall", 1),), slots=1, max_mm=130
    )
    plans = {
        "Rosie": replace(plan, footer=footer),
        "Max": replace(plan, footer=broken),
    }
    await _setup(hass, config_entry, plans)
    async_register(hass, {"riddle": riddle, "tall": tall})
    own = await _call(hass, "preview", type="person_slip", profile="rosie")
    usual = await _call(hass, "preview", type="person_slip", profile="max")
    assert ends[-1] == ((("Q", "A"),), ("X",))  # each source once
    assert own["length_mm"] > usual["length_mm"]


def test_a_recognized_day_says_its_name_once() -> None:
    once, twice = Canvas(576), Canvas(576)
    slip_layout.holiday(once, "Pi Day", "3.14, a number.")
    slip_layout.holiday(twice, "Pi Day", "Pi Day: 3.14, a number.")
    assert once.render()[0].tobytes() == twice.render()[0].tobytes()
