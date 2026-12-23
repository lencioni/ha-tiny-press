"""Per-person slips, built from segments.

A segment is an async function: it gets a ``SlipContext`` and returns a
``Block`` to draw, or None when it has nothing today. A ``SlipPlan`` says
which segments a person always gets and which take turns.

Any integration can add segments and plans by shipping a ``tiny_press.py``
(the Home Assistant "integration platform" pattern) with either of:

    async def async_get_segments(hass) -> dict[str, Segment]
    async def async_get_plans(hass) -> dict[str, SlipPlan]  # by profile name
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
import logging
import random
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.integration_platform import (
    async_process_integration_platforms,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN, DOTS_PER_MM, FEED_MM, PrintType
from .generators.rotation import Draw, Rotating, draw
from .profiles import Profile, find_any_profile
from .render.canvas import Canvas
from .render.layout import make_print_id
from .render.slip_layout import credit_line as draw_credits, upside_down as draw_told

if TYPE_CHECKING:
    from .coordinator import PrintJob, TinyPressCoordinator

_LOGGER = logging.getLogger(__name__)
SEGMENT_TIMEOUT = 20  # seconds; a slow source never holds up the slip
LINE = 24  # dots
ANSWER_GAP_MM = 25  # at least this much between a riddle and its answer


@dataclass(frozen=True, slots=True)
class SlipPlan:
    """What goes on one person's slip."""

    fixed: tuple[str, ...] = ()
    rotating: tuple[Rotating, ...] = ()
    slots: int = 2
    weekend_slots: int | None = None
    # Paper target, feed included. Rotating segments that don't fit are
    # swapped for ones that do; fixed segments always print.
    max_mm: int = 180
    # Always printed, like ``fixed``, but after the rotating segments.
    last: tuple[str, ...] = ()
    # Per-segment settings, by segment key.
    settings: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    # Draws the end of the slip its own way, answers and sources included.
    # Returns None for the usual end.
    footer: Callable[[SlipContext], Awaitable[Footer | None]] | None = None


# Gets the canvas, the answers (``Block.told``) and the sources.
type Footer = Callable[[Canvas, tuple[tuple[str, str], ...], tuple[str, ...]], None]


@dataclass(frozen=True, slots=True)
class Block:
    """Something to draw, with answer keys for any puzzle in it."""

    draw: Callable[[Canvas], None]
    answers: tuple[dict[str, Any], ...] = ()
    # (label, answer) pairs, printed upside down at the very end of the slip,
    # where nobody reads them by accident.
    told: tuple[tuple[str, str], ...] = ()
    # Where it came from. Printed once, in one small line that ends the slip.
    credits: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SlipContext:
    """What a segment gets to work with."""

    hass: HomeAssistant
    coordinator: TinyPressCoordinator
    profile: Profile
    day: date
    key: str  # the segment's own key
    settings: Mapping[str, Any]
    turn: int  # how often this segment came up before (see rotation.pool_index)
    yesterday: Draw

    @property
    def seed(self) -> int:
        """Return the same number all day for this person and segment."""
        text = f"{self.day.isoformat()}-{self.profile.id}-{self.key}"
        return random.Random(text).randrange(2**31)


type Segment = Callable[[SlipContext], Awaitable[Block | None]]


@dataclass
class _Registry:
    segments: dict[str, Segment] = field(default_factory=dict)
    plans: dict[str, SlipPlan] = field(default_factory=dict)


REGISTRY: HassKey[_Registry] = HassKey(f"{DOMAIN}_slips")


@callback
def async_register(
    hass: HomeAssistant,
    segments: Mapping[str, Segment] | None = None,
    plans: Mapping[str, SlipPlan] | None = None,
) -> None:
    """Add segments and plans (plans are matched to profiles by name)."""
    registry = hass.data[REGISTRY]
    registry.segments.update(segments or {})
    registry.plans.update({k.lower(): v for k, v in (plans or {}).items()})


async def _process_platform(hass: HomeAssistant, domain: str, platform: Any) -> None:
    """Take an integration's segments and plans."""
    segments = plans = None
    if hasattr(platform, "async_get_segments"):
        segments = await platform.async_get_segments(hass)
    if hasattr(platform, "async_get_plans"):
        plans = await platform.async_get_plans(hass)
    async_register(hass, segments, plans)
    _LOGGER.debug("Took slip segments and plans from %s", domain)


async def async_setup_slips(hass: HomeAssistant) -> None:
    """Register the built-in segments and look for other integrations' ones."""
    from .segments import SEGMENTS  # noqa: PLC0415

    hass.data[REGISTRY] = _Registry()
    async_register(hass, SEGMENTS)
    await async_process_integration_platforms(hass, DOMAIN, _process_platform)


def arrange(
    fixed: list[tuple[Block, int]], rest: list[tuple[Block, int]], between: int = 0
) -> list[Block]:
    """Order the slip so no riddle ends up right above its answer.

    Blocks come with their height in dots. The answers are at the very end, so
    the riddles go first among ``rest``. When too little comes after them, the
    last fixed block without a riddle moves down in between. ``between`` is the
    room a footer already leaves above the answers.
    """
    riddles = [found for found in rest if found[0].told]
    others = [found for found in rest if not found[0].told]
    fixed = list(fixed)
    apart = between + sum(size for _, size in others)
    if riddles and apart < ANSWER_GAP_MM * DOTS_PER_MM:
        for i in range(len(fixed) - 1, 0, -1):  # the first one is the heading
            if not fixed[i][0].told:
                others.insert(0, fixed.pop(i))
                break
    return [block for block, _ in (*fixed, *riddles, *others)]


async def _prepare(
    hass: HomeAssistant,
    ctx: SlipContext,
    segment: Segment | None,
    width: int,
) -> tuple[Block, int] | None:
    """Return a segment's block and height, or None. A broken one is left out."""
    if segment is None:
        _LOGGER.warning("No slip segment called %s", ctx.key)
        return None

    def measure(block: Block) -> int:
        canvas = Canvas(width)
        block.draw(canvas)
        if block.told:
            draw_told(canvas, block.told)
        if block.credits:
            draw_credits(canvas, block.credits)
        return canvas.height

    try:
        async with asyncio.timeout(SEGMENT_TIMEOUT):
            block = await segment(ctx)
            if block is None:
                return None
            return block, await hass.async_add_executor_job(measure, block)
    except Exception:  # an error never prints
        _LOGGER.exception("Slip segment %s failed", ctx.key)
        return None


def _usual_end(
    canvas: Canvas, told: tuple[tuple[str, str], ...], sources: tuple[str, ...]
) -> None:
    """End with the answers, upside down, and where things came from."""
    if told:
        draw_told(canvas, told)
    if sources:
        draw_credits(canvas, sources)


async def _footer(
    hass: HomeAssistant, ctx: SlipContext, plan: SlipPlan, width: int
) -> tuple[Footer, int, int]:
    """Return how the slip ends, the room that takes and the gap it leaves.

    Both are without any answers or sources in it. A footer may move up behind
    the end of the slip, so the gap is what it adds under a line of text.
    """

    def measure(footer: Footer) -> tuple[int, int]:
        footer(Canvas(width), (("Test", "7"),), ("Test",))
        empty, line = Canvas(width), Canvas(width)
        line.text("Test")
        before = line.height
        footer(empty, (), ())
        footer(line, (), ())
        # Its last line can be an answer.
        return empty.height, max(0, line.height - before - LINE)

    if plan.footer is not None:
        try:
            async with asyncio.timeout(SEGMENT_TIMEOUT):
                if found := await plan.footer(ctx):
                    sizes = await hass.async_add_executor_job(measure, found)
                    return found, *sizes
        except Exception:  # an error never prints
            _LOGGER.exception("The slip footer failed")
    return _usual_end, 0, 0


async def async_person_slip_job(
    hass: HomeAssistant, coordinator: TinyPressCoordinator, wanted: str | None
) -> PrintJob:
    """Build today's slip for one person."""
    from .coordinator import PrintJob  # noqa: PLC0415

    registry = hass.data[REGISTRY]
    profile = find_any_profile(dict(coordinator.config_entry.options), wanted or "")
    plan = registry.plans.get(profile.name.lower()) if profile else None
    if profile is None or plan is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_slip_plan",
            translation_placeholders={"profile": wanted or "-"},
        )
    today = dt_util.now().date()
    width = coordinator.width

    def draws() -> tuple[Draw, Draw]:
        return tuple(
            draw(plan.rotating, profile.id, day, plan.slots, plan.weekend_slots)
            for day in (today, today - timedelta(days=1))
        )

    now, yesterday = await hass.async_add_executor_job(draws)

    def context(key: str) -> SlipContext:
        return SlipContext(
            hass,
            coordinator,
            profile,
            today,
            key,
            plan.settings.get(key, {}),
            now.turns.get(key, 0),
            yesterday,
        )

    async def prepare(key: str) -> tuple[Block, int] | None:
        return await _prepare(hass, context(key), registry.segments.get(key), width)

    fixed: list[tuple[Block, int]] = []
    rest: list[tuple[Block, int]] = []
    footer, footer_room, between = await _footer(hass, context("footer"), plan, width)
    room = (plan.max_mm - FEED_MM) * DOTS_PER_MM - footer_room
    closing: list[tuple[Block, int]] = []
    always = await asyncio.gather(*(prepare(key) for key in (*plan.fixed, *plan.last)))
    for i, found in enumerate(always):
        if found:
            (fixed if i < len(plan.fixed) else closing).append(found)
            room -= found[1]
    chosen: list[str] = []
    too_big: tuple[str, tuple[Block, int]] | None = None
    for key in (*now.picked, *now.backups):
        if len(chosen) == len(now.picked):
            break
        found = await prepare(key)
        if found is None:
            continue
        if found[1] > room:
            too_big = too_big or (key, found)
            continue
        rest.append(found)
        room -= found[1]
        chosen.append(key)
    if not chosen and too_big:  # even a full day gets some fun
        chosen.append(too_big[0])
        rest.append(too_big[1])
    blocks = arrange(fixed, rest + closing, between)

    def build(paper: int) -> Canvas:
        canvas = Canvas(paper)
        for block in blocks:
            block.draw(canvas)
        footer(
            canvas,
            tuple(t for block in blocks for t in block.told),
            tuple(dict.fromkeys(c for block in blocks for c in block.credits)),
        )
        return canvas

    return PrintJob(
        type=PrintType.PERSON_SLIP,
        label=f"{profile.name}'s slip",
        print_id=make_print_id(random.Random(f"{today}-{profile.id}")),
        profile=profile.name,
        answers=tuple(a for block in blocks for a in block.answers),
        response={"segments": chosen},
        build=build,
    )
