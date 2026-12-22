"""Rotation: which segments a person's slip gets on a given day.

Pure and deterministic. Nothing is stored: a day's draw comes from replaying
every day since ``EPOCH``, seeded from the date and the person. So a preview,
its print and a reprint are identical, and cooldowns hold even when no slip
was printed the day before. Changing someone's table changes their replay.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
import random

EPOCH = date(2026, 12, 20)
SATURDAY = 5
SPARES = 2  # backups that count as used, since they may have been printed


@dataclass(frozen=True, slots=True)
class Rotating:
    """One segment in a person's rotation."""

    key: str
    weight: float
    cooldown: int = 1  # days between two prints: 2 is every other day at most
    weekend: float = 1.0  # weight multiplier on Saturday and Sunday
    # Goes on top and is never a backup, so ``Draw.picked`` says for sure
    # whether it printed (a quiz answered on the next day's slip).
    first: bool = False


@dataclass(frozen=True, slots=True)
class Draw:
    """One day's draw."""

    picked: tuple[str, ...] = ()
    # Tried in order when a pick has nothing to print or doesn't fit.
    backups: tuple[str, ...] = ()
    # How often each segment came up before this day, as a pick or a likely
    # backup. Walking a shuffled list by this number repeats nothing until
    # the list runs out.
    turns: dict[str, int] = field(default_factory=dict)


def _order(
    table: tuple[Rotating, ...], person: str, day: date, last: dict[str, date]
) -> list[str]:
    """Weighted order of today's eligible segments."""
    rng = random.Random(f"{day.isoformat()}-{person}")
    pool = [
        r
        for r in table
        if r.weight > 0
        and (r.key not in last or (day - last[r.key]).days >= r.cooldown)
    ]
    out = []
    while pool:
        weights = [
            r.weight * (r.weekend if day.weekday() >= SATURDAY else 1) for r in pool
        ]
        if not any(weights):
            break
        choice = rng.choices(range(len(pool)), weights)[0]
        out.append(pool.pop(choice).key)
    return out


def draw(
    table: tuple[Rotating, ...],
    person: str,
    day: date,
    slots: int,
    weekend_slots: int | None = None,
) -> Draw:
    """Draw ``day``'s segments for one person."""
    extra = slots if weekend_slots is None else weekend_slots
    firsts = {r.key for r in table if r.first}
    last: dict[str, date] = {}
    turns: dict[str, int] = {}
    current = min(EPOCH, day)
    while True:
        order = _order(table, person, current, last)
        count = extra if current.weekday() >= SATURDAY else slots
        picked = sorted(order[:count], key=lambda key: key not in firsts)
        backups = [key for key in order[count:] if key not in firsts]
        if current >= day:
            return Draw(tuple(picked), tuple(backups), dict(turns))
        for key in picked:
            last[key] = current
        for key in (*picked, *backups[:SPARES]):
            turns[key] = turns.get(key, 0) + 1
        current += timedelta(days=1)


def pool_index(count: int, turn: int, salt: str) -> int:
    """Return the item for the ``turn``-th print from a list of ``count``.

    Every round uses the same order, so an item is always ``count`` prints
    apart from itself.
    """
    order = list(range(count))
    random.Random(salt).shuffle(order)
    return order[turn % count]
