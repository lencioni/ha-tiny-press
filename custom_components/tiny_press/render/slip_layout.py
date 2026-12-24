"""Drawing for the segments of per-person slips.

Each function adds one segment to a canvas (executor work, like
``layout.py``). All but the header start with some white space.

Text is left-aligned, under a title with a thin line after it.
Only pictures to look at, puzzles and pre-reader pages are centered.
"""

from __future__ import annotations

from datetime import date
from functools import lru_cache
import itertools
import math
import re
from typing import Any
import unicodedata

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

from ..generators.crossword import Crossword
from ..generators.day_weather import Hour, clock, falling, feels_different
from ..generators.maze import Maze
from ..generators.morning import Quote
from ..generators.sudoku import Sudoku
from ..generators.weather import WeatherReport, condition_label
from ..generators.word_search import WordSearch
from .canvas import FONT_DIR, MARGIN, Canvas, font
from .greeting_art import WIDEST, picture
from .layout import (
    _checkbox_columns,
    crossword_drawing,
    make_print_id,
    maze_drawing,
    sudoku_drawing,
    weather_icon,
    word_search_drawing,
)
from .qr import QUIET, qr_image, qr_version

__all__ = ["make_print_id"]

SKY = {
    "sunny": "\u2600",
    "cloudy": "\u2601",
    "snowy": "\u2744",
    "rainy": "\U0001f327",
    "pouring": "\U0001f327",
}


def printable(text: str) -> str:
    """Drop emoji and other symbols the text fonts can't draw."""
    kept = "".join(
        ch
        for ch in text
        if ch not in "\ufe0f\u200d" and unicodedata.category(ch) not in ("So", "Cs")
    )
    return " ".join(kept.split())


@lru_cache(maxsize=16)
def _emoji_font(px: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_DIR / "NotoEmoji-Subset.ttf"), px)


def pictogram(glyph: str, box: int) -> Image.Image:
    """One line drawing (Noto Emoji), scaled to fit a ``box`` px square."""
    face = _emoji_font(box)
    left, top, right, bottom = face.getbbox(glyph)
    if (longest := max(right - left, bottom - top)) > box:
        face = _emoji_font(box * box // int(longest))
        left, top, right, bottom = face.getbbox(glyph)
    size = (int(right - left) + 2, int(bottom - top) + 2)
    img = Image.new("L", size, 255)
    ImageDraw.Draw(img).text((1 - left, 1 - top), glyph, font=face, fill=0)
    return img


def _centered(canvas: Canvas, img: Image.Image) -> None:
    block = Image.new("L", (canvas.width, img.height), 255)
    block.paste(img, ((canvas.width - img.width) // 2, 0))
    canvas.drawing(block)


def _row(canvas: Canvas, images: list[Image.Image], height: int) -> None:
    """Pictures side by side, evenly spread."""
    block = Image.new("L", (canvas.width, height), 255)
    cell = canvas.inner / len(images)
    for i, img in enumerate(images):
        x = MARGIN + cell * (i + 0.5) - img.width / 2
        block.paste(img, (int(x), (height - img.height) // 2))
    canvas.drawing(block)


def _together(canvas: Canvas, images: list[Image.Image], gap: int) -> None:
    """Pictures next to each other, the first one level with the text."""
    height = max(img.height for img in images)
    block = Image.new("L", (canvas.width, height), 255)
    x = MARGIN
    for img in images:
        left, _top, right, _bottom = ImageOps.invert(img).getbbox() or (0, 0, 1, 1)
        block.paste(img.crop((left, 0, right, img.height)), (x, height - img.height))
        x += right - left + gap
    canvas.drawing(block)


GAP = 24  # white space between segments
BODY = 22
SMALL = 18


def section(canvas: Canvas) -> None:
    """Start a segment: white space sets it apart from the one above."""
    canvas.space(GAP)


ART_GAP = 10  # between the greeting and its picture
ARROW = 11  # from the fact to the picture
LIGHT = "light"  # thin strokes: a printed dot is black or blank, never gray

# bold or not, LIGHT, or a font of its own for letters the slip's fonts lack
type Weight = bool | str | ImageFont.FreeTypeFont
type Runs = list[tuple[str, Weight]]


@lru_cache(maxsize=8)
def _light(px: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(
        str(FONT_DIR / "AtkinsonHyperlegibleNext-Light-Subset.ttf"), px
    )


_CLOCK = re.compile(r"(\d) ([AP]M)\b")  # "7 PM" stays on one line
type _Line = list[tuple[float, str, Weight]]  # where, word, weight


def _keep_company(
    lines: list[_Line], faces: dict[Weight, ImageFont.FreeTypeFont], width: int
) -> None:
    """Move a word down when the last line would have only one.

    The line above has to keep two of its own.
    """
    if len(lines) < 2:
        return
    above, last = ([w for w in line if w[1]] for line in lines[-2:])
    if len(last) != 1 or len(above) < 3:
        return
    _x, moved, moved_weight = above.pop()
    _x, word, weight = last[0]
    x = faces[moved_weight].getlength(moved + " ")
    if x + faces[weight].getlength(word) <= width:
        lines[-2:] = [above, [(0.0, moved, moved_weight), (x, word, weight)]]


def rich_text(width: int, runs: Runs, px: int = 24) -> tuple[Image.Image, float]:
    """Wrap bold, regular and light text together, left-aligned.

    Returns the picture and how far its last line reaches.
    """
    faces: dict[Weight, ImageFont.FreeTypeFont] = {
        False: font("sans", px, False),
        True: font("sans", px, True),
        LIGHT: _light(px),
        **{w: w for _text, w in runs if isinstance(w, ImageFont.FreeTypeFont)},
    }
    ascent, descent = faces[True].getmetrics()
    line_h = max(ascent + descent, round(px * (1.34 if px < 30 else 1.25)))
    lines: list[_Line] = [[]]
    x = 0.0
    for text, bold in runs:
        face = faces[bold]
        for word in _CLOCK.sub("\\1\u00a0\\2", text).split(" "):
            rest = word.replace("\u00a0", " ")
            if x and x + face.getlength(rest) > width:
                lines.append([])
                x = 0.0
            while face.getlength(rest) > width:  # a word longer than the line
                cut = len(rest)
                while cut > 1 and face.getlength(rest[:cut]) > width:
                    cut -= 1
                lines[-1].append((x, rest[:cut], bold))
                lines.append([])
                rest = rest[cut:]
            lines[-1].append((x, rest, bold))
            # A borrowed font may have no space.
            gap = faces[bold if isinstance(bold, (bool, str)) else False]
            x += face.getlength(rest) + gap.getlength(" ")
    _keep_company(lines, faces, width)
    img = Image.new("L", (width, line_h * len(lines)), 255)
    pen = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        for at, word, bold in line:
            base = i * line_h + ascent  # all weights stand on one line
            pen.text((at, base), word, font=faces[bold], fill=0, anchor="ls")
    at, word, bold = lines[-1][-1]
    return img, at + faces[bold].getlength(word)


def _indented(canvas: Canvas, img: Image.Image, indent: int = 0) -> None:
    block = Image.new("L", (canvas.width, img.height), 255)
    block.paste(img, (MARGIN + indent, 0))
    canvas.drawing(block)


def paragraph(canvas: Canvas, runs: Runs, px: int = BODY) -> None:
    """Add left-aligned text that can mix bold and regular."""
    _indented(canvas, rich_text(canvas.inner, runs, px)[0])


# Small pictures for headings: solid Material Design Icons, crisp in black.
ICONS = {
    "across": "\U000f0054",
    "alert": "\U000f0026",
    "baseball": "\U000f0852",
    "basketball": "\U000f0806",
    "bee": "\U000f0fa1",
    "book": "\U000f14f7",
    "bookmark": "\U000f00c0",
    "bookshelf": "\U000f125f",
    "broom": "\U000f00e2",
    "cake": "\U000f00eb",
    "calculator": "\U000f0a9a",
    "calendar": "\U000f00f6",
    "car": "\U000f010b",
    "chat": "\U000f0b79",
    "chess": "\U000f0858",
    "cjk": "\U000f1331",
    "clock": "\U000f0150",
    "comment": "\U000f0817",
    "countdown": "\U000f09d3",
    "dictionary": "\U000f061d",
    "down": "\U000f0045",
    "earth": "\U000f01e7",
    "egg": "\U000f0ab0",
    "feather": "\U000f06d3",
    "film": "\U000f0fce",
    "firework": "\U000f0e30",
    "flag": "\U000f023b",
    "flower": "\U000f024a",
    "football": "\U000f025d",
    "glass": "\U000f02a5",
    "grid": "\U000f02c1",
    "heart": "\U000f02d1",
    "history": "\U000f02da",
    "hockey": "\U000f087a",
    "key": "\U000f030b",
    "leaf": "\U000f032a",
    "letters": "\U000f020d",
    "lightbulb": "\U000f06e8",
    "list_search": "\U000f13b8",
    "magnify": "\U000f0349",
    "medal": "\U000f0987",
    "moon": "\U000f0594",
    "music": "\U000f0f70",
    "newspaper": "\U000f1001",
    "palette": "\U000f03d8",
    "party": "\U000f1056",
    "paw": "\U000f03e9",
    "peace": "\U000f0a51",
    "pencil": "\U000f03eb",
    "pi": "\U000f03ff",
    "pin": "\U000f034e",
    "pine": "\U000f0405",
    "pumpkin": "\U000f0ba3",
    "question": "\U000f02d7",
    "quote": "\U000f0757",
    "radio": "\U000f0439",
    "rocket": "\U000f14de",
    "rss": "\U000f046b",
    "school": "\U000f0474",
    "sign": "\U000f0781",
    "smile": "\U000f0c70",
    "snowflake": "\U000f0717",
    "star": "\U000f04ce",
    "store": "\U000f07c7",
    "sun": "\U000f05a8",
    "ticket": "\U000f0516",
    "todo": "\U000f0132",
    "tree": "\U000f0531",
    "trophy": "\U000f0538",
    "turkey": "\U000f171c",
    "tv": "\U000f07f4",
    "water": "\U000f058c",
}
# The first of these words in a day's name picks its picture.
OCCASIONS = {
    "christmas": "pine",
    "new year": "glass",
    "valentine": "heart",
    "halloween": "pumpkin",
    "thanksgiving": "turkey",
    "easter": "egg",
    "martin luther king": "peace",
    "independence": "firework",
    "juneteenth": "firework",
    "mother": "flower",
    "daylight": "clock",
    "winter": "snowflake",
    "spring": "flower",
    "summer": "sun",
    "autumn": "leaf",
    "fall": "leaf",
    "solstice": "sun",
    "day of school": "school",
    "pi day": "pi",
    "wildlife": "paw",
    "animal": "paw",
    "water": "water",
    "ocean": "water",
    "earth": "earth",
    "arbor": "tree",
    "bee": "bee",
    "asteroid": "rocket",
    "space": "rocket",
    "moon": "moon",
    "women": "star",
    "president": "flag",
    "memorial": "flag",
    "veteran": "flag",
    "labor": "flag",
    "flag": "flag",
}
ICON = 28  # px
ICON_GAP = 8  # px, from an icon or a box to its text


@lru_cache(maxsize=64)
def _icon(name: str, px: int = ICON) -> Image.Image:
    face = ImageFont.truetype(str(FONT_DIR / "MaterialDesignIcons-Subset.ttf"), px)
    img = Image.new("L", (px, px), 255)
    middle = (px // 2, px // 2)
    ImageDraw.Draw(img).text(middle, ICONS[name], font=face, fill=0, anchor="mm")
    return img


def heading(
    canvas: Canvas,
    title: str,
    icon: str | Image.Image | None = None,
    aside: str | Runs = "",
) -> None:
    """Add a bold title, with a thin line from its end to the edge.

    ``icon`` (one of ``ICONS``, or a picture) goes in front, ``aside`` is a few
    light words after the title, or runs with weights of their own.
    """
    picture = _icon(icon) if isinstance(icon, str) else icon
    indent = picture.width + ICON_GAP if picture else 0
    if isinstance(aside, str):
        aside = [(aside, LIGHT)] if aside else []
    runs: Runs = [(title, True), *aside]
    text, end = rich_text(canvas.inner - indent, runs, BODY)
    line_h = round(BODY * 1.34)
    tall = max(text.height, picture.height if picture else 0)
    img = Image.new("L", (canvas.inner, tall), 255)
    img.paste(text, (indent, 0))
    if picture:
        img.paste(picture, (0, max(0, (line_h - picture.height) // 2)))
    start = indent + int(end) + 12
    middle = text.height - line_h // 2
    if canvas.inner - start >= 24:
        ImageDraw.Draw(img).rectangle(
            (start, middle - 1, canvas.inner - 1, middle), fill=0
        )
    beside, canvas.beside = canvas.beside, None
    _indented(canvas, img)
    if beside and text.height <= line_h and start + 24 <= canvas.inner - WIDEST:
        _stretch(canvas, *beside, middle - 1)


def _stretch(canvas: Canvas, name: str, first: int, gap: int, line: int) -> None:
    """Run the picture beside the header down to the line of the last heading."""
    between = canvas.blocks[first + 1 : -1]
    if any(block.getextrema() != (255, 255) for block in between):
        return  # something else was printed in between
    if gap:
        canvas.blocks[first + 1 : -1] = [Image.new("L", (canvas.width, gap), 255)]
    blocks = canvas.blocks[first:]
    art = picture(name, sum(block.height for block in blocks[:-1]) + line)
    y = 0
    for block in blocks[:-1]:
        block.paste(
            255, (canvas.width - MARGIN - WIDEST, 0, canvas.width, block.height)
        )
    for block in blocks:
        block.paste(art, (canvas.width - MARGIN - art.width, -y))
        y += block.height


def marked(canvas: Canvas, icon: str, runs: Runs) -> None:
    """Add a line with an icon, its text in line with the headings'."""
    picture, indent = _icon(icon), ICON + ICON_GAP
    text, _end = rich_text(canvas.inner - indent, runs, BODY)
    img = Image.new("L", (canvas.inner, max(text.height, ICON)), 255)
    img.paste(text, (indent, 0))
    img.paste(picture, (0, max(0, (round(BODY * 1.34) - ICON) // 2)))
    _indented(canvas, img)


def small(canvas: Canvas, text: str) -> None:
    """Add a side note or a credit: small and light."""
    paragraph(canvas, [(text, LIGHT)], SMALL)


def titled(
    canvas: Canvas, title: str, text: str, icon: str | None = None, aside: str = ""
) -> None:
    """Add a segment that is a title with text under it."""
    section(canvas)
    heading(canvas, title, icon, aside)
    if text:
        paragraph(canvas, [(text, False)])


def beside(
    canvas: Canvas, picture: Image.Image, blocks: list[tuple[Runs, int]]
) -> None:
    """Add a picture on the left with lines of text (runs, px) to its right."""
    x = MARGIN + picture.width + 18
    texts = [rich_text(canvas.width - MARGIN - x, runs, px)[0] for runs, px in blocks]
    tall = sum(t.height for t in texts)
    block = Image.new("L", (canvas.width, max(picture.height, tall)), 255)
    block.paste(picture, (MARGIN, (block.height - picture.height) // 2))
    y = (block.height - tall) // 2
    for text in texts:
        block.paste(text, (x, y))
        y += text.height
    canvas.drawing(block)


def item_list(
    canvas: Canvas,
    title: str,
    rows: list[tuple[str, str | Runs]],
    icon: str | None = None,
) -> None:
    """Add a titled list with a hanging indent.

    Label ``[]`` draws a box to tick, as big as the heading's icon looks, and
    lines its text up with the heading's.
    """
    section(canvas)
    heading(canvas, title, icon)
    label_face, box = font("sans", BODY, True), 20
    label_w = int(max(label_face.getlength(label) for label, _t in rows))
    indent = label_w + 12 if label_w else 0
    if any(label == "[]" for label, _t in rows):
        indent = max(indent, ICON + ICON_GAP)
    for label, text in rows:
        runs = [(text, False)] if isinstance(text, str) else text
        img, _end = rich_text(canvas.inner - indent, runs, BODY)
        block = Image.new("L", (canvas.width, img.height), 255)
        pen = ImageDraw.Draw(block)
        if label == "[]":
            pen.rectangle((MARGIN, 4, MARGIN + box, 4 + box), outline=0, width=2)
        else:
            pen.text((MARGIN, 0), label, font=label_face, fill=0)
        block.paste(img, (MARGIN + indent, 0))
        canvas.drawing(block)


def header(
    canvas: Canvas,
    name: str,
    day: date,
    greeting: dict[str, Any],
    *,
    style: str = "greeting",
    fact: str = "",
) -> None:
    """Add the date, the greeting of the day, what it means and how to say it.

    A picture from where they say it goes at the right, with ``fact`` as its
    caption. Style ``name`` is a big centered name instead (pre-readers).
    """
    text, note = greeting["text"], greeting["note"]
    date_line = day.strftime("%A, %B %-d")
    art = greeting.get("art") if canvas.inner >= 500 else None
    room = canvas.inner - WIDEST - ART_GAP if art else canvas.inner
    words = Canvas(room + 2 * MARGIN)
    if style == "name":
        fact = ""
        words.title(name, px=64)
        line = f"{date_line} \u00b7 {text}!"
        words.text(line, px=_fitting(line, room, (20, 18, 16)), align="center")
    else:
        paragraph(words, [(date_line, True)], 22)
        line = f"{text}, {name}!"
        paragraph(words, [(line, True)], _fitting(line, room, (36, 34, 32, 30, 28)))
        px = _fitting(note, room, (22, 20, 18), bold=False)
        paragraph(words, [(note, False)], px)
        if art and fact:
            words.space(5)
            img = Image.new("L", (words.width, 24), 255)
            pen = ImageDraw.Draw(img)
            tip = words.width - MARGIN  # a thin arrow to the picture
            pen.line((tip - ARROW, 12, tip, 12), fill=0)
            pen.line((tip - 5, 7, tip, 12), fill=0)
            pen.line((tip - 5, 17, tip, 12), fill=0)
            end = (tip - ARROW - 6, 0)
            pen.text(end, fact, font=_light(SMALL), fill=0, anchor="ra")
            words.blocks.append(img)
    block = Image.new("L", (canvas.width, words.height), 255)
    y = 0
    for part in words.blocks:
        block.paste(part, (0, y))
        y += part.height
    if art:
        drawn = picture(art, block.height)
        block.paste(drawn, (canvas.width - MARGIN - drawn.width, 0))
        canvas.beside = (art, len(canvas.blocks), 7 if fact else 0)
    canvas.blocks.append(block)


def _fitting(line: str, room: int, sizes: tuple[int, ...], bold: bool = True) -> int:
    """Return the biggest size that fits on one line, or the smallest."""
    fits = (px for px in sizes if font("sans", px, bold).getlength(line) <= room)
    return next(fits, sizes[-1])


def holiday(canvas: Canvas, name: str, text: str, also: tuple[str, ...] = ()) -> None:
    """Add a recognized day: a picture, its name and what it's about."""
    low = name.lower()
    symbol = next((s for word, s in OCCASIONS.items() if word in low), "party")
    blocks: list[tuple[Runs, int]] = [([(name, True)], 32)]
    # The name is right above: "Pi Day: 3.14, ..." needn't say it again.
    text = re.sub(rf"^{re.escape(name)}[:!] ", "", text)
    if text.rstrip("!.") != f"Today is {name}":
        blocks.append(([(text, False)], BODY))
    if also:
        blocks.append(([(f"Also today: {', '.join(also)}", LIGHT)], SMALL))
    section(canvas)
    beside(canvas, _icon(symbol, 80), blocks)


def weather(canvas: Canvas, report: WeatherReport, *, rain: bool = True) -> None:
    """Sum up the day's weather in a heading (now, if there's no forecast)."""
    condition, parts = report.condition, []
    if report.days:
        today = report.days[0]
        condition = today.condition or condition
        for name, temp in (("high", today.high), ("low", today.low)):
            if temp is not None:
                parts.append(f"{name} {round(temp)}\u00b0")
        if rain and today.precip_chance is not None:
            parts.append(f"{round(today.precip_chance)}% rain")
    elif report.temperature is not None:
        parts.append(f"{round(report.temperature)}\u00b0 now")
    section(canvas)
    title = condition_label(condition)
    heading(canvas, title, weather_icon(condition, ICON), ", ".join(parts))


def day_chart(canvas: Canvas, hours: list[Hour], notes: list[tuple[str, str]]) -> None:
    """Chart the day: temperature, and bars for the chance of rain or snow.

    The numbers sit on the data, so there are no axes to look up, and the bars
    move up under the curve as far as they fit.
    """
    scale = canvas.inner / 560  # 58 mm paper
    plain, light = font("sans", int(20 * scale)), _light(int(18 * scale))
    line_h, curve_h = int(24 * scale), int(56 * scale)
    side = int(26 * scale)  # room for half a label at both ends
    first, last = hours[0].hour, hours[-1].hour
    differs = feels_different(hours)
    # Labels go on the side the other line isn't.
    under = differs and sum(h.feels - h.temp for h in hours) > 0
    # Where it feels like it is, one number is enough. The most extreme of the
    # others says which line it is.
    apart = [h for h in hours if h.hour % 3 == 0 and round(h.feels) != round(h.temp)]
    worst = (max if under else min)(apart, key=lambda h: h.feels, default=None)
    top = line_h + 4
    img = Image.new("L", (canvas.inner, top + curve_h + 8 * line_h), 255)
    pen = ImageDraw.Draw(img)
    step = (canvas.inner - 2 * side) / (last - first)

    def x(hour: float) -> float:
        return side + (hour - first) * step

    known = [h.temp for h in hours] + ([h.feels for h in hours] if differs else [])
    low, high = min(known), max(known)
    middle, span = (low + high) / 2, max(high - low, 12)  # a flat day stays flat

    def y(temp: float) -> float:
        return top + curve_h / 2 - (temp - middle) / span * curve_h

    def write(at: float, line: float, text: str, face: Any, above: bool) -> None:
        half = face.getlength(text) / 2
        at = min(max(at, half), canvas.inner - half)
        spot = (at, line + (-7 if above else 7))
        pen.text(spot, text, font=face, fill=0, anchor="mb" if above else "mt")

    def dot(at: float, line: float) -> None:
        pen.ellipse([at - 3, line - 3, at + 3, line + 3], fill=0)

    pen.line([(x(h.hour), y(h.temp)) for h in hours], fill=0, width=2, joint="curve")
    for h in hours:
        if h.hour % 3 == 0:
            at, line = x(h.hour), y(h.temp)
            dot(at, line)
            below = h.feels > h.temp if differs and h in apart else under
            write(at, line, f"{round(h.temp)}\u00b0", plain, not below)
            if differs:
                dot(at, y(h.feels))
            if differs and h in apart:
                text = f"{round(h.feels)}\u00b0"
                if h is worst:
                    text = f"feels like {text}"
                write(at, y(h.feels), text, light, below)
    if differs:
        for a, b in itertools.pairwise(hours):
            half = (a.feels + b.feels) / 2
            pen.line(
                [(x(a.hour), y(a.feels)), (x(a.hour + 0.5), y(half))], fill=0, width=2
            )

    base = _rain(img, hours, light, [x(h.hour) for h in hours], int(44 * scale))
    for h in hours:
        if h.hour % 3 == 0:
            name = clock(h.hour).capitalize() if h.hour == 12 else clock(h.hour)
            pen.text((x(h.hour), base + 5), name, font=plain, fill=0, anchor="mt")
    _indented(canvas, img.crop((0, 0, canvas.inner, base + line_h + 4)))
    if notes:
        _indented(canvas, _notes(canvas.inner, notes, int(22 * scale)))


def _rain(
    img: Image.Image, hours: list[Hour], face: Any, at: list[float], full: int
) -> int:
    """Add a bar with its number per hour, as close under the curve as they fit.

    ``full`` is the height for 100%, the same every day. Returns the bottom.
    """

    def ink(left: float, right: float) -> int:
        box = (max(0, int(left)), 0, min(img.width, int(right) + 1), img.height)
        found = ImageChops.invert(img.crop(box)).getbbox()
        return found[3] if found else 0

    lowest = ink(0, img.width)
    if max(h.rain for h in hours) < 15:
        return lowest + 4
    number_h = face.size
    step = at[1] - at[0]
    most = max(h.rain for h in hours)
    bars, told = [], None
    for h, spot in zip(hours, at, strict=True):
        if h.rain < 5:
            told = None
            continue
        # A number only where it changes, and always at the peak.
        new = told is None or abs(h.rain - told) >= 5 or (h.rain == most != told)
        number = f"{round(h.rain)}" if h.rain >= 10 and new else ""
        if number:
            told = h.rain
        bars.append((spot, max(2, round(h.rain / 100 * full)), number, h.rain >= 10))
    # What the numbers are, right after the rain or right before it.
    caption = f"% chance of {falling(hours)}"
    wide = face.getlength(caption)
    real = [spot for spot, _tall, _number, wet in bars if wet]
    after = real[-1] + step * 0.6
    before = real[0] - step * 0.6 - wide
    shorter = [tall for spot, tall, _number, _wet in bars if spot > real[-1]]
    if after + wide <= img.width:
        caption_x, lift = after, max(shorter, default=-6) + 10
    elif before >= 0:
        ahead = [tall for spot, tall, _number, _wet in bars if spot < real[0]]
        caption_x, lift = before, max(ahead, default=-6) + 10
    else:  # wet all day: on a line of its own
        caption_x = 0.0
        lift = max(b[1] for b in bars if b[0] < wide + step) + number_h + 8
    base = max(
        lowest + 4,
        ink(caption_x, caption_x + wide) + 6 + number_h + lift,
        *(
            ink(spot - step / 2, spot + step / 2) + 6 + tall + (number_h + 4) * bool(n)
            for spot, tall, n, _wet in bars
        ),
    )
    pen = ImageDraw.Draw(img)
    half = step * 0.16
    for spot, tall, number, _wet in bars:
        pen.rectangle([spot - half, base - tall, spot + half, base], fill=0)
        if number:
            pen.text((spot, base - tall - 4), number, font=face, fill=0, anchor="mb")
    pen.text((caption_x, base - lift), caption, font=face, fill=0, anchor="lb")
    return base


def _notes(width: int, notes: list[tuple[str, str]], px: int) -> Image.Image:
    """Lay out short notes side by side, each kept in one piece."""
    bold, plain = font("sans", px, True), font("sans", px)
    line_h = px * 4 // 3
    placed = []
    x = y = 0.0
    for label, text in notes:
        start = bold.getlength(label + " ")
        wide = start + plain.getlength(text)
        if x and x + wide > width:
            x, y = 0.0, y + line_h
        placed.append((x, y, start, label, text))
        x += wide + 20
    img = Image.new("L", (width, int(y) + line_h), 255)
    pen = ImageDraw.Draw(img)
    for x, y, start, label, text in placed:
        pen.text((x, y), label, font=bold, fill=0)
        pen.text((x + start, y), text, font=plain, fill=0)
    return img


def wear(
    canvas: Canvas,
    clothes: tuple[str, ...],
    condition: str | None,
    *,
    big: bool = False,
) -> None:
    """Add what to wear, as the end of the weather segment before it.

    ``big`` stands alone instead: a weather picture with large clothes under it.
    """
    if not big:
        canvas.space(12)
        size = int(60 * canvas.inner / 560)  # 58 mm paper gets smaller pictures
        _together(canvas, [pictogram(c, size) for c in clothes], size // 3)
        return
    section(canvas)
    glyph = SKY.get(condition or "")
    sky = pictogram(glyph, 140) if glyph else weather_icon(condition, 160)
    _centered(canvas, sky)
    canvas.space(12)
    _row(canvas, [pictogram(c, 104) for c in clothes], 110)


def event_list(canvas: Canvas, title: str, rows: list[tuple[str, str]]) -> None:
    """Events, all-day ones first and without a time."""
    if not any(when for when, _what in rows):
        rows = [("\u2022", what) for _when, what in rows]
    else:
        rows = [(when or "All day", what) for when, what in rows]
    item_list(canvas, title, rows, "calendar")


def checklist(
    canvas: Canvas,
    title: str,
    items: list[str | Runs],
    more: str | None = None,
    icon: str | None = None,
) -> None:
    """Add one box to tick per item."""
    if items:
        item_list(canvas, title, [("[]", item) for item in items], icon)
        if more:
            small(canvas, more)
    elif more:
        titled(canvas, title, more, icon)


def countdown(canvas: Canvas, label: str, when: date, days: int) -> None:
    """Days until something."""
    if days == 0:
        text, note = f"{label} is today!", ""
    elif days == 1:
        text, note = f"{label} is tomorrow!", ""
    else:
        text, note = f"{label} in {days} days", when.strftime("%A, %B %-d")
    titled(canvas, text, note, "countdown")


def _by_day(coming: list[tuple[date, str]]) -> list[tuple[date, list]]:
    return [
        (day, list(same)) for day, same in itertools.groupby(coming, lambda c: c[0])
    ]


def birthday(canvas: Canvas, today: list[str], coming: list[tuple[date, str]]) -> None:
    """Add today's birthdays and the next ones."""
    rows: list[tuple[str, str | Runs]] = []
    if today:
        rows.append(("Today", [(f"{' and '.join(today)}!", True)]))
    for day, same in _by_day(coming):
        names = " and ".join(name for _day, name in same)
        rows.append((day.strftime("%a, %b %-d"), names))
    item_list(canvas, "Birthdays", rows, "cake")


def upside_down(canvas: Canvas, told: tuple[tuple[str, str], ...]) -> None:
    """Add (label, answer) pairs that read right once the slip is turned."""
    section(canvas)
    page = Canvas(canvas.width)
    for label, answer in told:
        paragraph(page, [(f"{label}: ", True), (answer, False)], 20)
    canvas.drawing(page.render()[0].convert("L").rotate(180))


def credit_line(canvas: Canvas, credits_: tuple[str, ...]) -> None:
    """Add where things came from, each once, in small light type."""
    section(canvas)
    small(canvas, f"Sources: {', '.join(dict.fromkeys(credits_))}")


def passage(
    canvas: Canvas,
    title: str,
    text: str,
    credit: str | None = None,
    *,
    icon: str | None = None,
    aside: str = "",
) -> None:
    """Add a titled bit of text, ``credit`` gets its own line."""
    titled(canvas, title, text, icon, aside)
    if credit:
        small(canvas, credit)


def word(canvas: Canvas, name: str, meaning: str, example: str | None) -> None:
    """Add a word, what it means and how to use it."""
    text = meaning if meaning.endswith(".") else f"{meaning}."
    text = text[0].upper() + text[1:]
    titled(canvas, "Word of the day", text, "dictionary", name)
    if example:
        example = example[0].upper() + example[1:]
        paragraph(canvas, [(f"\u201c{example}\u201d", False)], 22)


def quote(
    canvas: Canvas, said: Quote, title: str = "Quote", icon: str = "quote"
) -> None:
    """Add a quote, with who said it in the heading.

    When that is too long for one line, the book it is from goes under the quote.
    """
    author, book = said.author or "", None
    runs: Runs = [(title, True), (author, LIGHT)]
    text, _end = rich_text(canvas.inner - ICON - ICON_GAP, runs, BODY)
    if text.height >= 2 * round(BODY * 1.34) and ", " in author:
        author, book = author.split(", ", 1)
    passage(canvas, title, f"\u201c{said.text}\u201d", book, icon=icon, aside=author)


def headlines(
    canvas: Canvas,
    title: str,
    items: list[tuple[str, str]],
    qr: bool = True,
    notes: list[str] | None = None,
) -> None:
    """Add (headline, link) pairs, each with its QR code in front.

    ``notes`` go under the headlines in small print, such as their sources.
    """
    versions = [qr_version(link) for _t, link in items if link] if qr else []
    fits = [v for v in versions if v and v <= 10]  # denser ones are left out
    if not fits:
        item_list(
            canvas, title, [("\u2022", text) for text, _link in items], "newspaper"
        )
        return
    section(canvas)
    heading(canvas, title, "newspaper")
    # One size for all, 3 dots per square, so the headlines line up.
    side = (17 + 4 * max(fits)) * 3
    x = MARGIN + side + 18
    for i, (text, link) in enumerate(items):
        canvas.space(14 if i else 4)
        room = canvas.width - MARGIN - x
        words = rich_text(room, [(text, False)], BODY)[0]
        if notes:
            note = rich_text(room, [(notes[i], LIGHT)], SMALL)[0]
            both = Image.new("L", (room, words.height + note.height), 255)
            both.paste(words, (0, 0))
            both.paste(note, (0, words.height))
            words = both
        block = Image.new("L", (canvas.width, max(side, words.height)), 255)
        if code := qr_image(link, side + 6 * QUIET, max(fits)):
            code = code.crop(ImageOps.invert(code).getbbox())
            block.paste(code, (MARGIN, (block.height - code.height) // 2))
        block.paste(words, (x, (block.height - words.height) // 2))
        canvas.drawing(block)


def maze(canvas: Canvas, puzzle: Maze) -> None:
    """Add a maze as wide as the paper."""
    titled(canvas, "Maze", "Start at the dot, find the star.", "sign")
    canvas.drawing(maze_drawing(canvas.width, puzzle))


def word_search(canvas: Canvas, puzzle: WordSearch) -> None:
    """Add a word search with its word list."""
    titled(canvas, "Word search", "", "list_search")
    canvas.drawing(word_search_drawing(canvas.width, puzzle))
    canvas.space(4)
    canvas.drawing(_checkbox_columns(canvas.width, puzzle.words, px=22))


def mini_sudoku(canvas: Canvas, puzzle: Sudoku) -> None:
    """Add a small sudoku."""
    titled(
        canvas,
        "Mini sudoku",
        f"Write 1 to {puzzle.size} once in every row, column and box.",
        "grid",
    )
    _centered(canvas, sudoku_drawing(int(canvas.width * 0.8), puzzle))


def crossword(canvas: Canvas, puzzle: Crossword) -> None:
    """Add a crossword with its clues, across first."""
    titled(canvas, "Crossword", "", "pencil")
    canvas.space(4)
    canvas.drawing(crossword_drawing(canvas.width, puzzle))
    canvas.space(8)
    gap = 20
    column = (canvas.inner - gap) // 2
    sides = [_clues(puzzle, direction, column) for direction in ("across", "down")]
    block = Image.new("L", (canvas.width, max(side.height for side in sides)), 255)
    for i, side in enumerate(sides):
        block.paste(side, (MARGIN + i * (column + gap), 0))
    canvas.drawing(block)


def _clues(puzzle: Crossword, direction: str, width: int) -> Image.Image:
    """Draw one direction's clues as a column."""
    face, indent = font("sans", BODY, True), ICON + ICON_GAP
    name, _end = rich_text(width - indent, [(direction.capitalize(), True)], BODY)
    top = Image.new("L", (width, max(name.height, ICON)), 255)
    top.paste(name, (indent, 0))
    arrow = _icon(direction)
    top.paste(arrow, (0, max(0, (name.height - ICON) // 2)))
    ink = ImageOps.invert(arrow.convert("L")).getbbox() or (0, 0, ICON, ICON)
    parts = [top]
    for entry in sorted(puzzle.entries, key=lambda e: e.number):
        if entry.direction != direction:
            continue
        text, _end = rich_text(width - indent, [(entry.clue, False)], BODY)
        row = Image.new("L", (width, text.height), 255)
        number = str(entry.number)  # centered under the arrow
        left, _top, right, _bottom = face.getbbox(number)
        x = round((ink[0] + ink[2] - left - right) / 2)
        ImageDraw.Draw(row).text((x, 0), number, font=face, fill=0)
        row.paste(text, (indent, 0))
        parts.append(row)
    column = Image.new("L", (width, sum(part.height for part in parts)), 255)
    y = 0
    for part in parts:
        column.paste(part, (0, y))
        y += part.height
    return column


# Pre-reader pictures: centered, and the small line is for the grown-up.


def _for_grown_ups(canvas: Canvas, text: str) -> None:
    canvas.text(text, px=20, align="center")


def big_picture(
    canvas: Canvas, glyph: str, caption: str | None = None, share: float = 0.7
) -> None:
    """One picture, ``share`` of the paper's width."""
    section(canvas)
    canvas.space(6)
    _centered(canvas, pictogram(glyph, int(canvas.inner * share)))
    canvas.space(8)
    if caption:
        _for_grown_ups(canvas, caption)


def counting(canvas: Canvas, glyph: str, number: int) -> None:
    """Add ``number`` pictures, each with a dot under it to touch."""
    section(canvas)
    canvas.space(6)
    box = 92
    for start in range(0, number, 5):
        count = min(5, number - start)
        _row(canvas, [pictogram(glyph, box)] * count, box + 4)
        dot = Image.new("L", (30, 30), 255)
        ImageDraw.Draw(dot).ellipse((2, 2, 27, 27), outline=0, width=4)
        _row(canvas, [dot] * count, 40)
    _for_grown_ups(canvas, f"How many? ({number})")


def _dashed_circle(size: int, dash: int = 9) -> Image.Image:
    img = Image.new("L", (size, size), 255)
    pen = ImageDraw.Draw(img)
    for angle in range(0, 360, 15):
        pen.arc((4, 4, size - 5, size - 5), angle, angle + dash, fill=0, width=5)
    return img


def sticker(canvas: Canvas) -> None:
    """Add an empty circle to put a sticker in."""
    section(canvas)
    canvas.space(6)
    _centered(canvas, _dashed_circle(int(canvas.width * 0.36)))
    _for_grown_ups(canvas, "Put a sticker here")


def connect_dots(
    canvas: Canvas,
    points: tuple[tuple[int, int], ...],
    extras: tuple[tuple[str, tuple[int, ...]], ...],
    name: str,
) -> None:
    """Add numbered dots to join. Points are on a 100 by 100 grid.

    ``extras`` are parts already drawn: ("dot", (x, y, r)) or ("line", (x, y, ...)).
    """
    section(canvas)
    canvas.space(4)
    size, pad = int(canvas.inner * 0.54), 54
    img = Image.new("L", (size + 2 * pad, size + 2 * pad), 255)
    pen = ImageDraw.Draw(img)

    def at(x: float, y: float) -> tuple[float, float]:
        return pad + x * size / 100, pad + y * size / 100

    for kind, numbers in extras:
        if kind == "dot":
            (x, y), r = at(*numbers[:2]), numbers[2] * size / 100
            pen.ellipse((x - r, y - r, x + r, y + r), outline=0, width=4)
        else:
            pairs = [at(*numbers[i : i + 2]) for i in range(0, len(numbers), 2)]
            pen.line(pairs, fill=0, width=4, joint="curve")
    face = font("sans", 30, True)
    mid_x = sum(x for x, _y in points) / len(points)
    mid_y = sum(y for _x, y in points) / len(points)
    for i, (px, py) in enumerate(points, 1):
        x, y = at(px, py)
        r = 9
        pen.ellipse((x - r, y - r, x + r, y + r), fill=0)
        if i == 1:  # a ring marks the start
            pen.ellipse((x - 17, y - 17, x + 17, y + 17), outline=0, width=3)
        away = math.hypot(px - mid_x, py - mid_y) or 1
        reach = 36 if i == 1 else 30
        spot = (x + (px - mid_x) / away * reach, y + (py - mid_y) / away * reach)
        pen.text(spot, str(i), font=face, fill=0, anchor="mm")
    _centered(canvas, img)
    last = len(points)
    _for_grown_ups(canvas, f"Connect the dots, 1 to {last}, back to 1 ({name})")


def trace(canvas: Canvas, rows: list[tuple[str, str, str]]) -> None:
    """Add dashed paths to trace: (from picture, to picture, shape)."""
    section(canvas)
    box = 84
    for start, end, shape in rows:
        block = Image.new("L", (canvas.width, 104), 255)
        left, right = pictogram(start, box), pictogram(end, box)
        block.paste(left, (MARGIN, (104 - left.height) // 2))
        block.paste(
            right, (canvas.width - MARGIN - right.width, 52 - right.height // 2)
        )
        pen = ImageDraw.Draw(block)
        x0, x1 = MARGIN + box + 22, canvas.width - MARGIN - box - 22
        path = []
        for x in range(x0, x1 + 1, 2):
            t = (x - x0) / (x1 - x0) * 3
            if shape == "wave":
                y = 52 + 32 * math.sin(t * math.tau)
            elif shape == "zigzag":
                y = 52 + 32 * (4 * abs(t - math.floor(t + 0.5)) - 1)
            else:
                y = 52.0
            path.append((x, y))
        gone = 0.0
        for a, b in itertools.pairwise(path):
            if gone % 24 < 14:
                pen.line((a, b), fill=0, width=6)
            gone += math.dist(a, b)
        canvas.drawing(block)
    _for_grown_ups(canvas, "Trace the paths with a finger or a crayon")


def picture_row(
    canvas: Canvas, glyphs: list[str], caption: str, blank: bool = False
) -> None:
    """Add a row of pictures, ``blank`` leaves a circle to draw the next in."""
    section(canvas)
    canvas.space(6)
    box = min(104, canvas.inner // (len(glyphs) + blank) - 12)
    images = [pictogram(g, box) for g in glyphs]
    if blank:
        images.append(_dashed_circle(box))
    _row(canvas, images, box + 8)
    _for_grown_ups(canvas, caption)


def hollow_name(canvas: Canvas, name: str) -> None:
    """Add a name in big hollow letters, to trace or color in."""
    section(canvas)
    px = 190
    while font("sans", px, True).getlength(name) * 1.12 > canvas.inner:
        px -= 6
    face = font("sans", px, True)
    left, top, right, bottom = face.getbbox(name, stroke_width=4)
    gap = px // 14
    img = Image.new(
        "L", (int(right - left) + gap * len(name) + 8, int(bottom - top) + 10), 255
    )
    pen, x = ImageDraw.Draw(img), 4.0
    for letter in name:
        pen.text(
            (x, 4 - top),
            letter,
            font=face,
            fill=255,
            stroke_width=4,
            stroke_fill=0,
        )
        x += face.getlength(letter) + gap
    _centered(canvas, img)
    _for_grown_ups(canvas, "Trace or color the letters")
