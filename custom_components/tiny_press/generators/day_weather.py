"""The day's weather by the hour, and what about it is worth a mention.

Works in degrees Fahrenheit and miles per hour, like the US formulas for what
it feels like.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

GAP = 5  # degrees between the real temperature and what it feels like
STICKY = 60  # dew point where the air starts to feel humid
WINDY = 20  # mph
UV_LEVELS = ((11, "extreme"), (8, "very high"), (6, "high"), (3, "moderate"))


@dataclass(frozen=True, slots=True)
class Hour:
    """One hour of the forecast."""

    hour: int
    temp: float
    rain: float = 0  # chance in percent, of snow too
    dew_point: float | None = None
    humidity: float | None = None
    wind: float = 0
    uv: float | None = None
    condition: str = ""

    @property
    def feels(self) -> float:
        """What it feels like."""
        return feels_like(self.temp, self.wind, self.humidity)


def feels_like(temp: float, wind: float, humidity: float | None) -> float:
    """Wind chill or heat index, as the National Weather Service has them."""
    if temp <= 50 and wind > 3:
        chill = wind**0.16
        return 35.74 + 0.6215 * temp - 35.75 * chill + 0.4275 * temp * chill
    if temp < 80 or humidity is None:
        return temp
    t, h = temp, humidity
    index = (
        -42.379
        + 2.04901523 * t
        + 10.14333127 * h
        - 0.22475541 * t * h
        - 0.00683783 * t * t
        - 0.05481717 * h * h
        + 0.00122874 * t * t * h
        + 0.00085282 * t * h * h
        - 0.00000199 * t * t * h * h
    )
    if h < 13 and t <= 112:
        index -= (13 - h) / 4 * math.sqrt((17 - abs(t - 95)) / 17)
    elif h > 85 and t <= 87:
        index += (h - 85) / 10 * (87 - t) / 5
    return max(index, t)


def clock(hour: int) -> str:
    """Return "6 AM", "noon" or "3 PM"."""
    if hour == 12:
        return "noon"
    return f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"


def feels_different(hours: list[Hour]) -> bool:
    """Tell whether it ever feels clearly colder or hotter than it is."""
    return any(abs(h.feels - h.temp) >= GAP for h in hours)


def falling(hours: list[Hour]) -> str:
    """Name what the chance is of: rain, snow or both."""
    wet = [h.condition for h in hours if h.rain >= 15]
    snow = any("snow" in c for c in wet)
    rain = any(c in ("rainy", "pouring", "lightning-rainy", "snowy-rainy") for c in wet)
    if snow and rain:
        return "rain or snow"
    return "snow" if snow else "rain"


def notes(hours: list[Hour]) -> list[tuple[str, str]]:
    """List what matters today besides the chart, as (label, text)."""
    out = []
    dew = max((h.dew_point for h in hours if h.dew_point is not None), default=0)
    if dew >= STICKY:
        word = "sticky" if dew < 65 else "muggy" if dew < 70 else "very muggy"
        out.append(("Dew point", f"{round(dew)}\u00b0, {word}"))
    sun = max(hours, key=lambda h: h.uv or 0)
    for least, level in UV_LEVELS:
        if round(sun.uv or 0) >= least:
            out.append(("UV", f"{round(sun.uv or 0)} at {clock(sun.hour)}, {level}"))
            break
    gust = max(hours, key=lambda h: h.wind)
    if gust.wind >= WINDY:
        out.append(("Wind", f"{round(gust.wind)} mph at {clock(gust.hour)}"))
    return out
