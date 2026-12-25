"""A small picture for each language a slip greets in.

Patterns and crafts people there are proud of, drawn for Tiny Press and much
simplified. They come as tall as asked, but are never stretched: patterns get
more rows, and pictures get bigger, up to ``WIDEST`` dots wide. Ojibwe, Hawaiian and Māori get plants and animals, because their patterns
are not ours to copy.
"""

# ruff: noqa: D401, PLR0917

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
import itertools
import math
import random

from PIL import Image, ImageDraw, ImageFont

from .canvas import FONT_DIR, font

WIDE, TALL = 88, 140  # what they're drawn at
WIDEST = 100
AIR = 6  # dots between a picture and the line below, see ``apart``
K = 4  # drawn this much bigger, for smooth edges

type Point = tuple[float, float]
type Art = Callable[[int], Image.Image]
ART: dict[str, Art] = {}


def art(draw: Art) -> Art:
    """List a pattern that draws itself at any height."""
    ART[draw.__name__] = draw
    return draw


def repeats(every: float) -> Callable[[Callable[[], Pen]], Callable[[], Pen]]:
    """List a pattern that starts over after so many dots."""

    def add(draw: Callable[[], Pen]) -> Callable[[], Pen]:
        def rows(height: int) -> Image.Image:
            sheet = draw().im
            period = every * K
            start = period if 2 * every <= TALL else 0
            out = Image.new("L", (sheet.width, height * K))
            for y in range(out.height):
                row = int(start + y % period)
                out.paste(sheet.crop((0, row, sheet.width, row + 1)), (0, y))
            return out.resize((WIDE, height), Image.Resampling.BOX)

        ART[draw.__name__] = rows
        return draw

    return add


def drawing(draw: Callable[[], Pen]) -> Callable[[], Pen]:
    """List a picture that keeps its proportions."""

    def scaled(height: int) -> Image.Image:
        size = min(height / TALL, WIDEST / WIDE)
        wide, high = round(WIDE * size), min(height, round(TALL * size))
        im = draw().im.resize((wide, high), Image.Resampling.BOX)
        if high == height:
            return im
        # Too tall for it: its first and last rows go on, sky or ground.
        out, above = Image.new("L", (wide, height)), (height - high) // 2
        for y in range(height):
            row = min(max(y - above, 0), high - 1)
            out.paste(im.crop((0, row, wide, row + 1)), (0, y))
        return out

    ART[draw.__name__] = scaled
    return draw


def apart[**P, T](draw: Callable[P, T]) -> Callable[P, T]:
    """Keep a listed picture off the line below it, with ``AIR`` in between.

    For a thing with an outline of its own, like a spoon. Patterns run on to the
    line, and what grows or stands may stand on it.
    """
    whole = ART[draw.__name__]
    # A drawing stops growing at its widest, and then floats in the middle.
    most = math.inf if whole is draw else TALL * WIDEST // WIDE

    def above(height: int) -> Image.Image:
        tall = int(min(height, most))
        ink = whole(tall).point(lambda v: 255 if v < 128 else 0).getbbox()
        # Some have a little air of their own.
        more = max(0, AIR - (tall - ink[3])) if ink else 0
        im = whole(tall - more)
        out = Image.new("L", (im.width, height), 255)
        out.paste(im, (0, (height - tall) // 2))
        return out

    ART[draw.__name__] = above
    return draw


@lru_cache(maxsize=8)
def picture(name: str, height: int) -> Image.Image:
    """Return a picture by name, in black and white."""
    return ART[name](height).point(lambda v: 0 if v < 128 else 255)


class Pen:
    """Draws shapes on a big sheet, in slip dots."""

    def __init__(self, bg: int = 255, tall: int = TALL) -> None:
        """Start with an empty sheet."""
        self.im = Image.new("L", (WIDE * K, tall * K), bg)
        self.d = ImageDraw.Draw(self.im)

    def poly(self, pts: list[Point], c: int = 0) -> None:
        """Fill a shape."""
        self.d.polygon([(x * K, y * K) for x, y in pts], fill=c)

    def ell(
        self, x: float, y: float, rx: float, ry: float | None = None, c: int = 0
    ) -> None:
        """Fill a circle, or an ellipse."""
        ry = rx if ry is None else ry
        box = ((x - rx) * K, (y - ry) * K, (x + rx) * K, (y + ry) * K)
        self.d.ellipse(box, fill=c)

    def ring(
        self,
        x: float,
        y: float,
        rx: float,
        t: float = 1.6,
        ry: float | None = None,
    ) -> None:
        """Draw a circle's outline, or an ellipse's."""
        ry = rx if ry is None else ry
        box = ((x - rx) * K, (y - ry) * K, (x + rx) * K, (y + ry) * K)
        self.d.ellipse(box, outline=0, width=int(t * K))

    def line(self, pts: list[Point], t: float = 1.8, c: int = 0) -> None:
        """Draw a line with round ends."""
        q = [(x * K, y * K) for x, y in pts]
        self.d.line(q, fill=c, width=max(1, int(t * K)), joint="curve")
        r = t * K / 2
        for x, y in (q[0], q[-1]):
            self.d.ellipse((x - r, y - r, x + r, y + r), fill=c)

    def rect(self, x: float, y: float, right: float, low: float, c: int = 0) -> None:
        """Fill a rectangle."""
        self.d.rectangle((x * K, y * K, right * K - 1, low * K - 1), fill=c)

    def text(self, x: float, y: float, text: str, px: int, c: int = 0) -> None:
        """Write a word around a point."""
        face = font("sans", px * K, True)
        self.d.text((x * K, y * K), text, font=face, fill=c, anchor="mm")

    def glyph(self, x: float, y: float, glyph: str, size: int) -> None:
        """Draw a picture from the emoji font around a point."""
        face = ImageFont.truetype(str(FONT_DIR / "NotoEmoji-Subset.ttf"), size * K)
        self.d.text((x * K, y * K), glyph, font=face, fill=0, anchor="mm")

    def done(self) -> Image.Image:
        """Return the sheet at its printed size."""
        return self.im.resize((WIDE, self.im.height // K), Image.Resampling.BOX)


def bez(*p: Point, n: int = 24) -> list[Point]:
    """Return a curve pulled towards the points in between."""

    def at(t: float) -> Point:
        q = list(p)
        while len(q) > 1:
            q = [
                (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
                for a, b in itertools.pairwise(q)
            ]
        return q[0]

    return [at(i / n) for i in range(n + 1)]


def turn(
    pts: list[Point], a: float, cx: float = 0, cy: float = 0, s: float = 1
) -> list[Point]:
    """Turn a shape clockwise, scale it and move it to a point."""
    c, n = math.cos(a), math.sin(a)
    return [(cx + s * (x * c - y * n), cy + s * (x * n + y * c)) for x, y in pts]


def petal(length: float, wide: float, n: int = 20) -> list[Point]:
    """Return a pointed petal, up from 0, 0."""
    ts = [i / n for i in range(n + 1)]
    side = [(wide * math.sin(math.pi * t), -length * t) for t in ts]
    return side + [(-x, y) for x, y in reversed(side)]


def flower(
    p: Pen, x: float, y: float, r: float, n: int = 5, wide: float = 0.34, c: int = 0
) -> None:
    """Draw a flower with pointed petals."""
    for i in range(n):
        p.poly(turn(petal(r, r * wide), 2 * math.pi * i / n, x, y), c)
    p.ell(x, y, r * 0.2, c=255 - c)


def leaf(
    p: Pen, x: float, y: float, length: float, wide: float, a: float, c: int = 0
) -> None:
    """Draw a leaf with a vein, or a small white one without."""
    p.poly(turn(petal(length, wide), a, x, y), c)
    if c == 0:
        p.line(turn([(0, -length * 0.15), (0, -length * 0.8)], a, x, y), 1.2, 255)


def tulip(p: Pen, x: float, y: float, s: float, a: float = 0) -> None:
    """Draw a tulip."""
    side = [(3.5, -6), (9, -14), (9.5, -2), (5, 6), (0, 8)]
    shape = [(0, -17), *side, *((-u, v) for u, v in reversed(side[:-1]))]
    p.poly(turn(shape, a, x, y, s))
    p.poly(turn(petal(9, 2.2), a, *turn([(0, 4)], a, x, y, s)[0], s=s), 255)


DITHER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))


def tone(height: int, dark: Callable[[int, int], float]) -> Image.Image:
    """Return a cloth from how dark each dot is, 0 to 1."""
    im = Image.new("L", (WIDE, height), 255)
    for y in range(height):
        for x in range(WIDE):
            if dark(x, y) * 16 > DITHER[y % 4][x % 4] + 0.5:
                im.putpixel((x, y), 0)
    return im


def stitches(
    height: int, cell: int, filled: Callable[[int, int], bool], *, cross: bool = False
) -> Image.Image:
    """Return a cloth from which stitches (column, row) are dark."""
    im = Image.new("L", (WIDE, height), 255)
    pen = ImageDraw.Draw(im)
    columns = WIDE // cell
    left = (WIDE - columns * cell) // 2
    for row in range(-(-height // cell)):
        for column in range(columns):
            if not filled(column, row):
                continue
            x, y, e = left + column * cell, row * cell, cell - 2
            if cross:
                pen.line((x, y, x + e, y + e), fill=0)
                pen.line((x + e, y, x, y + e), fill=0)
                pen.line((x, y + 1, x + e - 1, y + e), fill=0)
                pen.line((x + e, y + 1, x + 1, y + e), fill=0)
            else:
                pen.rectangle((x, y, x + cell - 1, y + cell - 1), fill=0)
    return im


@drawing
def french() -> Pen:
    """Fleurs-de-lis."""
    p = Pen()
    for x, y in ((22, 24), (66, 24), (44, 70), (0, 70), (88, 70), (22, 116), (66, 116)):
        p.glyph(x, y, "\u269c", 40)
    return p


@art
def german(h: int) -> Image.Image:
    """Bavarian lozenges."""
    return tone(h, lambda x, y: (x + y * 0.75) // 20 % 2 == (x - y * 0.55) // 20 % 2)


@art
def italian(h: int) -> Image.Image:
    """Florentine flame stitch."""
    tones, steps = (1, 0, 0.5, 0, 1, 0.12), (0, 8, 15, 21, 26, 29, 29, 26, 21, 15, 8)
    return tone(h, lambda x, y: tones[(y + steps[x // 4 % 11] + 4) // 8 % 6])


@art
def portuguese(h: int) -> Image.Image:
    """The wave paving of Lisbon."""
    return tone(h, lambda x, y: (y + 6.5 * math.sin(math.pi * x / 22)) // 11.7 % 2 == 0)


def _star(k: int) -> list[Point]:
    """Return the squares of an eight-pointed knitted star."""
    side = range(-2 * k, 2 * k + 1)
    return [
        (x, y)
        for y in side
        for x in side
        if 1 <= min(abs(x), abs(y)) <= k and 1 <= abs(abs(x) - abs(y)) <= k
    ]


@art
def norwegian(h: int) -> Image.Image:
    """Selbu roses."""
    im = Image.new("L", (WIDE, h), 255)
    pen = ImageDraw.Draw(im)

    def dot(x: float, y: float) -> None:
        pen.rectangle((x - 1, y - 1, x + 1, y + 1), fill=0)

    for middle in range(35, h + 35, 70):
        for x, y in _star(5):
            dot(44 + 3 * x, middle + 3 * y)
    for y in range(0, h + 12, 70):
        for x in (0, WIDE - 1):
            for a in range(-4, 5):
                for b in range(-4, 5):
                    if abs(a) + abs(b) in (0, 3, 4):
                        dot(x + 3 * a, y + 3 * b)
    return im


@art
def romanian(h: int) -> Image.Image:
    """Cross-stitch from an embroidered blouse."""

    def filled(i: int, j: int) -> bool:
        x, k = abs(i - 8), j % 14
        m = x + abs(k - 7)
        if x >= 7:
            return x == 8 or j % 2 == 0
        return x < 6 and (m in (0, 2, 3, 6, 7) or k == x == 0 or m > 10)

    return stitches(h, 5, filled, cross=True)


@art
def ukrainian(h: int) -> Image.Image:
    """Vyshyvanka embroidery."""

    def filled(i: int, j: int) -> bool:
        x, y = int(abs(i - 10.5)), abs(j % 20 - 10)
        low, high = sorted((x, y))
        m = x + y
        if m < 8:
            return m == 0 or (1 <= low <= 2 and 1 <= high - low <= 2)
        return m in (9, 10, 14, 16)

    return stitches(h, 4, filled)


SWEATER = [
    "#.#.#.#.",
    "........",
    "...#....",
    "..###...",
    ".#####..",
    "###.###.",
    ".#####..",
    "..###...",
    "...#....",
    "........",
    "#######.",
    ".#####.#",
    "..###.##",
    "...#.###",
    "..###.##",
    ".#####.#",
    "#######.",
    "........",
    ".#...#..",
    "###.###.",
    ".#...#..",
    "........",
    "...#...#",
    "..#.#.#.",
    ".#...#..",
    "#..#..#.",
    ".#...#..",
    "..#.#.#.",
    "...#...#",
    "........",
    "########",
    "#.#.#.#.",
    ".#.#.#.#",
    "########",
    "........",
]


@art
def icelandic(h: int) -> Image.Image:
    """The yoke of a wool sweater."""
    return stitches(h, 4, lambda i, j: SWEATER[j % len(SWEATER)][(i + 1) % 8] == "#")


KEY = (
    "#######.",
    "#.....#.",
    "#.###.#.",
    "#.#...#.",
    "#.#####.",
    "#.......",
    "########",
)


@art
def greek(h: int) -> Image.Image:
    """The Greek key."""
    im = Image.new("L", (WIDE, h), 255)
    band = stitches(28, 4, lambda x, y: KEY[y][x % 8] == "#")
    gaps = max(1, round((h - 28) / 40))
    for i in range(gaps + 1):
        im.paste(band, (0, round(i * (h - 28) / gaps)))
    return im


@art
def japanese(h: int) -> Image.Image:
    """Seigaiha, the overlapping waves."""
    im = Image.new("L", (WIDE * K, h * K), 255)
    pen = ImageDraw.Draw(im)
    r = 16 * K
    for row in range(2 * h // 16 + 3):
        for i in range(-1, 5):
            x, y = i * 2 * r + row % 2 * r, row * r // 2
            for size in (1, 0.68, 0.36):
                for q, c in ((size * r, 0), ((size - 0.1) * r, 255)):
                    pen.ellipse((x - q, y - q, x + q, y + q), fill=c)
    return im.resize((WIDE, h), Image.Resampling.BOX)


PATCHES = (
    (0, 0, 38, 30, "|"), (38, 0, 88, 18, ""), (38, 18, 62, 52, ":"),
    (62, 18, 88, 52, "-"), (0, 30, 20, 72, "#"), (20, 30, 38, 52, ""),
    (20, 52, 60, 72, "/"), (60, 52, 88, 84, "."), (0, 72, 34, 104, "."),
    (34, 72, 60, 96, "#"), (34, 96, 72, 118, "|"), (60, 84, 88, 96, ":"),
    (72, 96, 88, 140, ""), (0, 104, 34, 140, "\\"), (34, 118, 52, 140, "-"),
    (52, 118, 72, 140, "#"),
)  # fmt: skip
CLOTH: dict[str, Callable[[int, int], bool]] = {
    "": lambda x, y: False,
    "#": lambda x, y: True,
    "|": lambda x, y: x % 4 == 0,
    "-": lambda x, y: y % 4 == 0,
    ":": lambda x, y: (x + y) % 2 == 0,
    ".": lambda x, y: x % 4 == y % 4 == 1,
    "/": lambda x, y: (x + y) % 5 == 0,
    "\\": lambda x, y: (x - y) % 5 == 0,
}


@art
def korean(h: int) -> Image.Image:
    """Bojagi, a wrapping cloth pieced from scraps."""
    im = Image.new("L", (WIDE, h), 255)
    pen = ImageDraw.Draw(im)
    for again in range(0, h, TALL):
        for left, top, right, low, cloth in PATCHES:
            for y in range(top, min(low, h - again)):
                for x in range(left, right):
                    if CLOTH[cloth](x, y):
                        im.putpixel((x, y + again), 0)
            box = (left, top + again, right - 1, low + again - 1)
            pen.rectangle(box, outline=255, width=3)
            pen.rectangle(box, outline=0)
    return im


@drawing
def arabic() -> Pen:
    """Tiles with eight-pointed stars."""
    p = Pen()
    for row in range(3):
        for column in range(2):
            x, y = column * 44 + 22, (row + 0.5) * TALL / 3
            for r, c in ((22, 0), (20.2, 255), (12.1, 0)):
                star = [
                    (
                        r * (0.765 if i % 2 else 1) * math.cos(i * math.pi / 8),
                        r * (0.765 if i % 2 else 1) * math.sin(i * math.pi / 8),
                    )
                    for i in range(16)
                ]
                p.poly([(x + u, y + v * 1.06) for u, v in star], c)
    for y in (0, TALL / 3, 2 * TALL / 3, TALL):
        for x in (0, 44, 88):
            p.poly([(x - 6, y), (x, y - 6), (x + 6, y), (x, y + 6)])
    return p


@art
def somali(h: int) -> Image.Image:
    """Alindi cloth, striped and checked."""
    warp = [1] * 3 + [0] * 4 + [1] * 3 + [0.5] * 14 + [1] * 2 + [0] * 3 + [1] * 2
    warp += [0.12] * 13
    weft = [1, 1, 0, 0, 0, 0, 1, 1] + [0] * 27

    def dark(x: int, y: int) -> float:
        thread = warp[x % len(warp)]
        over = x % 2 == y % 2 or thread == 0
        return max(thread, weft[(y + 14) % len(weft)] if over else 0)

    return tone(h, dark)


@art
def scottish(h: int) -> Image.Image:
    """The Black Watch tartan, at half its thread count."""
    threads = (
        ("b", 11),
        ("k", 1),
        ("b", 1),
        ("k", 1),
        ("b", 1),
        ("k", 8),
        ("g", 8),
        ("k", 2),
        ("g", 8),
        ("k", 8),
        ("b", 8),
        ("k", 2),
    )
    half = "".join(color * n for color, n in threads)
    sett = half + half[::-1]

    def dark(x: int, y: int) -> bool:
        across = (y + len(sett) // 2 - h // 2) % len(sett)
        down = (x + len(sett) // 2 - WIDE // 2) % len(sett)
        color = sett[down] if (x + y) % 4 < 2 else sett[across]
        if color == "b":
            return (x + y) % 4 == 1 or ((x + y) % 4 == 3 and x % 2 == 0)
        return color == "k" or (x % 4, y % 4) in ((0, 1), (2, 3))

    return tone(h, dark)


@art
def basque(h: int) -> Image.Image:
    """Linen with seven stripes."""
    im = tone(h, lambda x, y: x % 4 == 1 and y % 4 == x // 4 % 2 * 2)
    pen = ImageDraw.Draw(im)
    x = 0
    for wide in (3, 5, 8, 14, 8, 5, 3):
        pen.rectangle((x - 1, 0, x + wide, h), fill=255)
        pen.rectangle((x, 0, x + wide - 1, h), fill=0)
        x += wide + 7
    return im


@art
def lithuanian(h: int) -> Image.Image:
    """A woven sash: toothed diamonds with horns, and rakes."""

    def filled(i: int, j: int) -> bool:
        x, y = min(abs(i - 6), abs(i - 34)), abs(j - 7)
        m = x + y
        if x <= 6 and (m in (0, 1, 5, 6) or (m == 3 and x * y == 0)):
            return True
        if (y == 6 and 1 <= x <= 3) or (y == 5 and x == 3):
            return True
        middle = abs(i - 20)
        rake = middle in (2, 3) or (j % 2 == 1 and middle == 1) or j % 4 == 3
        return middle <= 3 and y <= 6 and rake

    im = Image.new("L", (WIDE, h), 255)
    pen = ImageDraw.Draw(im)
    band = stitches(30, 2, lambda a, b: filled(a - 1, b))
    for y in range(3, h, 38):
        im.paste(band, (0, y))
        pen.rectangle((0, y + 33, WIDE - 1, y + 34), fill=0)
    return im


@art
def robot(h: int) -> Image.Image:
    """BEEP BOOP in binary, a letter in each column."""
    im = Image.new("L", (WIDE, h), 255)
    pen = ImageDraw.Draw(im)
    wide, high = WIDE / 9, h / 8
    for i, letter in enumerate("BEEP BOOP"):
        for j, bit in enumerate(f"{ord(letter):08b}"):
            x, middle = round(i * wide) + 1, round((j + 0.5) * high)
            if bit == "1":
                pen.rectangle((x, middle - 6, x + 6, middle + 6), fill=0)
            else:
                pen.rectangle((x + 3, middle - 1, x + 4, middle), fill=0)
    return im


@repeats(30 * math.sqrt(3))
def spanish() -> Pen:
    """A tile pattern from the Alhambra."""
    p = Pen()
    s = 30
    high = s * math.sqrt(3) / 2
    amp = 5.5

    def side(a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy)
        nx, ny = -dy / L, dx / L
        return [
            (
                a[0] + dx * t + nx * amp * math.sin(2 * math.pi * t),
                a[1] + dy * t + ny * amp * math.sin(2 * math.pi * t),
            )
            for t in [i / 24 for i in range(24)]
        ]

    for r in range(-1, 7):
        for c in range(-2, 5):
            x = c * s + (r % 2) * s / 2 - 3
            y = r * high + high + 5
            a, b, q = (x, y), (x + s, y), (x + s / 2, y - high)
            p.poly(side(a, b) + side(b, q) + side(q, a))
    return p


@apart
@drawing
def swedish() -> Pen:
    """Dala horses."""
    p = Pen()
    body = [
        (20, 1),
        (25, 5),
        (30, 7),
        (38, 15),
        (46, 24),
        (64, 23),
        (75, 26),
        (80, 34),
        (79, 46),
        (78, 63),
        (63, 63),
        (62, 49),
        (46, 47),
        (38, 49),
        (38, 63),
        (23, 63),
        (22, 44),
        (19, 32),
        (18, 23),
        (9, 28),
        (3, 25),
        (4, 17),
        (12, 8),
        (17, 6),
    ]
    for oy in (3, 72):
        g = [(x + 3, y + oy) for x, y in body]
        p.poly(g)

        def o(x: float, y: float, top: int = oy) -> Point:
            return (x + 3, y + top)

        p.ell(*o(15, 12), 1.6, c=255)
        p.line([o(20, 6), o(16, 24)], 1.6, 255)
        p.line([o(11, 9), o(9, 27)], 1.4, 255)
        p.line([o(27, 8), o(24, 32)], 1.5, 255)
        p.line(bez(o(45, 25), o(44, 40), o(60, 40), o(62, 24)), 1.8, 255)
        p.line(bez(o(49, 25), o(49, 34), o(57, 34), o(58, 24)), 1.4, 255)
        for a in range(5):
            p.ell(
                *o(
                    53.5 + 11.5 * math.cos(math.pi * (a + 1) / 6),
                    30 + 13 * math.sin(math.pi * (a + 1) / 6),
                ),
                1.2,
                c=255,
            )
        flower(p, *o(33, 35), 6, 6, 0.3, 255)
        flower(p, *o(71, 37), 5.5, 6, 0.3, 255)
        for x in (23, 63):
            p.line([o(x, 58), o(x + 15, 58)], 1.6, 255)
    return p


@drawing
def danish() -> Pen:
    """A woven paper heart."""
    p = Pen()
    s = 52
    r = s / 2
    c = math.sqrt(0.5)
    tip = (44, 130)

    def A(u, v):
        return (
            tip[0] + (v - u) * c,
            tip[1] - (u + v) * c,
        )  # u to the left, v to the right

    # lobes sit past the far sides of the square
    lx, ly = A(s, r)
    rx, ry = A(r, s)
    p.line(bez((44, 57), (20, -14), (68, -14), (44, 57)), 5)
    p.ell(lx, ly, r)
    p.ell(rx, ry, r)
    p.ell(rx, ry, r - 1.8, c=255)
    p.poly([A(0, 0), A(s, 0), A(s, s), A(0, s)])
    n = 4
    q = s / n
    for i in range(n):
        for j in range(n):
            if (i + j) % 2 == 0:
                p.poly(
                    [
                        A(i * q, j * q),
                        A(i * q + q, j * q),
                        A(i * q + q, j * q + q),
                        A(i * q, j * q + q),
                    ],
                    255,
                )
    p.line([A(0, 0), A(s, 0)], 2)
    p.line([A(0, 0), A(0, s)], 2)
    p.line([A(s, 0), A(s, s)], 1.4)
    p.line([A(0, s), A(s, s)], 1.4)
    return p


@drawing
def dutch() -> Pen:
    """A windmill and tulips."""
    p = Pen()
    p.poly([(33, 58), (55, 58), (62, 112), (26, 112)], 0)
    p.poly([(35, 60), (53, 60), (59.5, 110), (28.5, 110)], 255)
    p.poly([(31, 58), (35, 48), (44, 43), (53, 48), (57, 58)])
    for y in range(66, 110, 8):
        p.line([(34 - (y - 60) * 0.13, y), (54 + (y - 60) * 0.13, y)], 0.8)
    p.rect(39, 96, 49, 112)
    p.rect(40, 72, 48, 81)
    p.line([(44, 72), (44, 81)], 1.2, 255)
    p.line([(22, 88), (66, 88)], 2.4)
    p.line([(24, 82), (24, 88)], 1)
    p.line([(64, 82), (64, 88)], 1)
    for a in (0.5, 0.5 + math.pi / 2, 0.5 + math.pi, 0.5 + 3 * math.pi / 2):
        L = 44
        p.line(turn([(0, 0), (0, -L)], a, 44, 48), 2.4)
        q = [(1, -12), (10, -12), (10, -L), (1, -L)]
        p.poly(turn(q, a, 44, 48), 255)
        p.line(turn([*q, q[0]], a, 44, 48), 1.3)
        for k in range(1, 5):
            p.line(turn([(1, -12 - k * 6.4), (10, -12 - k * 6.4)], a, 44, 48), 1)
        p.line(turn([(5.5, -12), (5.5, -L)], a, 44, 48), 1)
    p.ell(44, 48, 4)
    p.rect(0, 112, 88, 113.6)
    for _i, x in enumerate((10, 27, 44, 61, 78)):
        y = 122
        p.poly(
            [
                (x - 5.5, y - 6),
                (x - 2.6, y - 2),
                (x, y - 7),
                (x + 2.6, y - 2),
                (x + 5.5, y - 6),
                (x + 5, y + 2),
                (x, y + 5),
                (x - 5, y + 2),
            ]
        )
        p.line([(x, y + 4), (x, 140)], 1.5)
        p.line(bez((x, 138), (x - 6, 134), (x - 6, 128)), 1.8)
        p.line(bez((x, 138), (x + 6, 134), (x + 6, 128)), 1.8)
    return p


@drawing
def finnish() -> Pen:
    """Himmeli, a straw mobile."""
    p = Pen()

    def octa(x, y, r, h, t=1.7):
        T, B, L, R, F, G = (
            (x, y),
            (x, y + 2 * h),
            (x - r, y + h),
            (x + r, y + h),
            (x - r * 0.25, y + h + r * 0.28),
            (x + r * 0.25, y + h - r * 0.28),
        )
        for a in (L, R, F):
            p.line([T, a], t)
            p.line([a, B], t)
        for a in (G,):
            p.line([T, a], t * 0.65)
            p.line([a, B], t * 0.65)
        p.line([L, F, R], t)
        p.line([L, G, R], t * 0.65)
        return L, R, B

    p.line([(44, 0), (44, 8)], 1.2)
    L, R, B = octa(44, 8, 30, 33, 1.9)
    for q in (L, R):
        p.line([q, (q[0], q[1] + 7)], 1)
        octa(q[0], q[1] + 7, 12, 14, 1.5)
    p.line([B, (44, B[1] + 6)], 1)
    octa(44, B[1] + 6, 17, 25, 1.7)
    return p


@repeats(56)
def polish() -> Pen:
    """Peacock eyes from Bolesławiec pottery."""
    p = Pen()
    for r in range(-1, 6):
        for c in range(-1, 4):
            x = c * 29.3 + (r % 2) * 14.67
            y = r * 28 + 0
            p.ell(x, y, 12.2)
            p.ell(x, y, 9.2, c=255)
            p.ell(x, y, 6.8)
            p.ell(x, y, 2.2, c=255)

            p.ell(x + 14.67, y, 1.7)
            p.ell(x + 14.67, y - 4.6, 1.3)
            p.ell(x + 14.67, y + 4.6, 1.3)
    return p


@repeats(96)
def czech() -> Pen:
    """Indigo blueprint cloth."""
    p = Pen(bg=0)
    for r in range(4):
        for c in range(3):
            x = c * 44 + (r % 2) * 22
            y = 22 + r * 48 - 14
            flower(p, x, y, 10, 6, 0.3, 255)
            p.line(bez((x, y + 10), (x + 2, y + 18), (x - 3, y + 28)), 1.6, 255)
            leaf(p, x + 1, y + 17, 9, 2.8, 1.1, 255)
            leaf(p, x, y + 22, 9, 2.8, -1.1, 255)
            for k in range(8):
                p.ell(
                    x + 22 + 5.5 * math.cos(k * math.pi / 4),
                    y + 5.5 * math.sin(k * math.pi / 4),
                    1.1,
                    c=255,
                )
            p.ell(x + 22, y, 1.8, c=255)
            for k in range(3):
                p.ell(x + 22, y + 14 + k * 5, 1.1, c=255)
    return p


@repeats(35)
def croatian() -> Pen:
    """The checkerboard."""
    p = Pen()
    for j in range(8):
        for i in range(5):
            if (i + j) % 2 == 0:
                p.rect(i * 17.6, j * 17.5, (i + 1) * 17.6, (j + 1) * 17.5)
    return p


@drawing
def hungarian() -> Pen:
    """An embroidered bouquet."""
    p = Pen()
    p.line(bez((44, 140), (44, 110), (44, 80)), 2.2)
    for d in (-1, 1):
        p.line(bez((44, 128), (44 + d * 24, 124), (44 + d * 28, 98)), 2)
        p.line(bez((44, 96), (44 + d * 22, 92), (44 + d * 26, 62)), 2)
        leaf(p, 44, 118, 20, 5, d * 1.0)
        leaf(p, 44 + d * 3, 86, 18, 4.5, d * 0.95)
        leaf(p, 44 + d * 24, 116, 16, 4.5, d * 2.2)
        tulip(p, 44 + d * 28, 92, 0.95, d * 0.25)
        flower(p, 44 + d * 27, 52, 14, 7, 0.3)
        p.ring(44 + d * 27, 52, 4.4, 1.3)
        for k in range(3):
            p.ell(44 + d * (10 + k * 6), 14 + k * 5, 2)
        p.line(bez((44, 40), (44 + d * 10, 30), (44 + d * 10, 16)), 1.4)
    p.ell(44, 60, 17)
    p.ell(44, 60, 14.5, c=255)
    for i in range(10):
        p.poly(turn(petal(13.5, 3.3), i * math.pi / 5, 44, 60))
    p.ell(44, 60, 4.5, c=255)
    p.ell(44, 60, 2.4)
    tulip(p, 44, 26, 1.2)
    return p


@repeats(93.4)
def turkish() -> Pen:
    """Iznik tulips."""
    p = Pen()
    for r in range(-1, 4):
        for c in range(-1, 4):
            x = c * 44 + (r % 2) * 22
            y = r * 46.7 + 23
            o = [
                (
                    x + 22 * math.cos(math.pi * t / 2) ** 1.3 * 1,
                    y + 46.7 * math.sin(math.pi * t / 2) * 1.0,
                )
                for t in [i / 20 for i in range(21)]
            ]
            for sx in (-1, 1):
                for sy in (-1, 1):
                    p.line([(x + sx * (X - x), y + sy * (Y - y)) for X, Y in o], 2)
            tl = [
                (0, -22),
                (3.6, -12),
                (9, -19),
                (9.5, -4),
                (5, 5),
                (0, 7),
                (-5, 5),
                (-9.5, -4),
                (-9, -19),
                (-3.6, -12),
            ]
            p.poly(turn(tl, 0, x, y))
            p.poly(turn(petal(17, 2.2), 0, x, y + 1), 255)
            p.line([(x, y + 6), (x, y + 26)], 1.7)
            for d in (-1, 1):
                p.poly(turn(petal(17, 2.6), d * 0.62, x, y + 25))
    return p


@apart
@drawing
def russian() -> Pen:
    """Nesting dolls."""
    p = Pen()

    def doll(x: float, b: float, high: float) -> None:
        s = high / 100

        def q(u: float, v: float) -> Point:
            return (x + u * s, b - 100 * s + v * s)

        p.ell(*q(0, 24), 24 * s, 24 * s)
        p.ell(*q(0, 66), 33.5 * s, 34 * s)
        p.rect(q(-21, 0)[0], q(0, 88)[1], q(21, 0)[0], b)
        p.poly([q(-23, 30), q(23, 30), q(30, 52), q(-30, 52)])
        p.ell(*q(0, 26), 14.5 * s, 14 * s, c=255)
        p.poly([q(-15, 24), q(0, 13), q(15, 24), q(12, 14), q(0, 10), q(-12, 14)])
        for d in (-1, 1):
            p.ell(*q(d * 5.5, 27), 1.9 * s)
            p.ell(*q(d * 9, 32), 1.5 * s)
        p.line(bez(q(-4, 33), q(0, 36), q(4, 33)), 1.8 * s)
        p.ell(*q(0, 71), 22 * s, 22 * s, c=255)
        for i in range(6):
            p.poly(turn(petal(12, 4.3), i * math.pi / 3, *q(0, 66), s=s))
        p.ell(*q(0, 66), 3 * s, c=255)
        p.line([q(0, 78), q(0, 91)], 2.2 * s)
        for d in (-1, 1):
            p.poly(turn(petal(13, 3.5), d * 1.1, *q(0, 89), s=s))
        p.poly([q(0, 44), q(-9, 50), q(-7, 40)], 255)
        p.poly([q(0, 44), q(9, 50), q(7, 40)], 255)
        p.line([q(-19, 95), q(19, 95)], 1.8 * s, 255)

    doll(36, 138, 124)
    # a white edge around the small one in front
    p.ell(68, 95.4, 16, c=255)
    p.ell(68, 119, 21.3, 21.5, c=255)
    doll(68, 138, 56)
    return p


@apart
@drawing
def mandarin() -> Pen:
    """A window lattice."""
    p = Pen()
    t = 2.2
    for oy in (0, 70):

        def a(*q: Point, top: int = oy) -> None:
            p.line([(x, y + top) for x, y in q], t)

        a((1, 1), (87, 1), (87, 69), (1, 69), (1, 1))
        for x, y in ((10, 10), (20, 19), (30, 28)):
            a((x, y), (88 - x, y), (88 - x, 70 - y), (x, 70 - y), (x, y))
        a((44, 1), (44, 10))
        a((44, 60), (44, 69))
        a((1, 35), (10, 35))
        a((78, 35), (87, 35))
        for d in (0, 1):
            for x in (27, 61):
                a((x, 10 + d * 41), (x, 19 + d * 41))
            for y in (23, 47):
                a((10 + d * 58, y), (20 + d * 58, y))
        a((44, 19), (44, 28))
        a((44, 42), (44, 51))
        a((20, 35), (30, 35))
        a((58, 35), (68, 35))
    return p


@apart
@drawing
def cantonese() -> Pen:
    """A junk, with battened sails."""
    p = Pen()

    def sail(b, tip, n):
        l0, l1, r1, r0 = b
        p.poly(b)
        for i in range(1, n):
            t = i / n
            A = (l0[0] + (l1[0] - l0[0]) * t, l0[1] + (l1[1] - l0[1]) * t)
            B = (r0[0] + (r1[0] - r0[0]) * t, r0[1] + (r1[1] - r0[1]) * t)
            p.line([(A[0] - 1, A[1]), (B[0] + 1, B[1])], 1.3, 255)

    p.line([(46, 2), (46, 104)], 2)
    p.line([(18, 38), (18, 104)], 1.8)
    p.line([(76, 46), (76, 100)], 1.6)
    sail([(24, 16), (30, 92), (66, 88), (56, 5)], 0, 8)
    sail([(6, 50), (9, 92), (26, 90), (22, 42)], 0, 5)
    sail([(68, 56), (69, 90), (86, 88), (80, 50)], 0, 4)
    p.poly(
        [
            (2, 92),
            (14, 102),
            (64, 102),
            (70, 94),
            (87, 90),
            (80, 113),
            (74, 118),
            (18, 118),
            (9, 110),
        ]
    )
    p.line([(12, 107), (80, 105)], 1.4, 255)
    for k in range(3):
        y = 122 + k * 7
        p.line([(x, y + 2.2 * math.sin(x / 5 + k * 2)) for x in range(-1, 90)], 1.7)
    return p


@repeats(46.67)
def indonesian() -> Pen:
    """Kawung batik."""
    p = Pen()
    for r in range(-1, 5):
        for c in range(-1, 4):
            for ox, oy in ((0, 0), (22, 23.3)):
                x, y = c * 44 + ox, r * 46.67 + oy
                for i in range(4):
                    a = math.pi / 4 + i * math.pi / 2
                    cx, cy = (
                        x + 11 * 1.0 * math.sin(a) * 1.41,
                        y - 11.67 * math.cos(a) * 1.41,
                    )
                    [
                        (7.2 * math.sin(t), -12.6 * math.cos(t))
                        for t in [k * math.pi / 16 for k in range(32)]
                    ]
                    if ox:
                        continue
                    b = [
                        (6.9 * math.sin(t), -13 * math.cos(t))
                        for t in [k * math.pi / 16 for k in range(32)]
                    ]
                    p.poly(turn(b, a, cx, cy))
                    p.poly(turn(b, a, cx, cy, 0.76), 255)
                    p.ell(*turn([(0, -4)], a, cx, cy)[0], 1.5)
                    p.ell(*turn([(0, 4)], a, cx, cy)[0], 1.5)
                if ox == 0:
                    p.poly([(x - 2.4, y), (x, y - 2.4), (x + 2.4, y), (x, y + 2.4)])
                else:
                    p.poly([(x - 2.4, y), (x, y - 2.4), (x + 2.4, y), (x, y + 2.4)])
    return p


@drawing
def tagalog() -> Pen:
    """A parol, the star lantern."""
    p = Pen()
    x, y = 44, 48
    R = 41
    p.ring(x, y, R * 0.8, 2)
    st = [
        (
            R * (1 if i % 2 == 0 else 0.42) * math.sin(i * math.pi / 5),
            -R * (1 if i % 2 == 0 else 0.42) * math.cos(i * math.pi / 5),
        )
        for i in range(10)
    ]
    p.poly(turn(st, 0, x, y))
    p.poly(turn(st, 0, x, y, 0.86), 255)
    for i in range(10):
        if i % 2 == 0:
            p.poly(
                [
                    (x, y),
                    turn([st[i]], 0, x, y, 0.8)[0],
                    turn([st[(i + 1) % 10]], 0, x, y, 0.8)[0],
                ]
            )
        p.line([(x, y), turn([st[i]], 0, x, y, 0.86)[0]], 1.2, 255 if i % 2 else 0)
    p.ell(x, y, 7, c=255)
    flower(p, x, y, 6.5, 6, 0.3)
    for d in (-1, 1):
        bx, by = x + d * R * 0.588, y + R * 0.81
        p.line([(bx, by), (bx, by + 8)], 1.6)
        p.ell(bx, by + 10, 4)
        for k in range(-3, 4):
            p.line(
                [(bx + k * 0.8, by + 12), (bx + k * 2.4, by + 48 - abs(k) * 1.5)], 1.3
            )
    return p


@repeats(46.67)
def thai() -> Pen:
    """Four-petal flowers."""
    p = Pen()
    for r in range(-1, 4):
        for c in range(-1, 3):
            for ox, oy, big in ((22, 23.3, 1), (0, 0, 0)):
                x, y = c * 44 + ox, r * 46.67 + oy
                if big:
                    for i in range(4):
                        a = i * math.pi / 2
                        L = 20
                        pt = [
                            (0, 0),
                            (6, -5),
                            (8.5, -10),
                            (5.5, -14),
                            (2.4, -16),
                            (0, -L),
                            (-2.4, -16),
                            (-5.5, -14),
                            (-8.5, -10),
                            (-6, -5),
                        ]
                        p.poly(turn(pt, a, x, y))
                        p.poly(turn(pt, a, x, y - 0, 0.58), 255)
                        p.poly(turn(petal(8, 1.7), a, x, y))
                        p.poly(turn(petal(13.5, 2.3), a + math.pi / 4, x, y))
                    p.ell(x, y, 5.4, c=255)
                    p.ring(x, y, 5, 1.4)
                    p.ell(x, y, 2)
                else:
                    p.poly([(x - 7, y), (x, y - 7), (x + 7, y), (x, y + 7)])
                    p.poly(
                        [(x - 3.6, y), (x, y - 3.6), (x + 3.6, y), (x, y + 3.6)], 255
                    )
                    p.ell(x, y, 1.3)
            x, y = c * 44, r * 46.67
            for A, B in (
                ((x + 7, y + 7.4), (x + 15, y + 16)),
                ((x + 29, y + 31), (x + 37, y + 39.3)),
                ((x + 37, y + 7.4), (x + 29, y + 16)),
                ((x + 15, y + 31), (x + 7, y + 39.3)),
            ):
                p.line([A, B], 1.4)
    return p


def buta(p: Pen, x: float, y: float, s: float, f: int = 1) -> None:
    """Draw a paisley."""
    out = bez(
        (0, 20), (-20, 20), (-19, -4), (-4, -10), (4, -14), (6, -22), (-1, -26)
    ) + bez((-1, -26), (13, -26), (13, -10), (17, 2), (16, 20), (0, 20))

    def q(pts, k=1, oy=0):
        return [(x + f * X * s * k, y + (Y * k + oy) * s) for X, Y in pts]

    p.poly(q(out))
    p.poly(q(out, 0.78, 2), 255)
    p.poly(q(out, 0.55, 4))
    p.ell(x, y + 8 * s, 3 * s, c=255)
    for a in range(9):
        t = math.pi * (0.08 + a / 8 * 0.84)
        p.ell(x + f * 20.5 * s * math.cos(t), y + (5 + 20 * math.sin(t)) * s, 1.2)


@repeats(96)
def hindi() -> Pen:
    """Block-printed paisley."""
    p = Pen()
    for x, y, f in (
        (22, 34, 1),
        (66, 34, 1),
        (0, 82, -1),
        (44, 82, -1),
        (88, 82, -1),
        (22, 128, 1),
        (66, 128, 1),
    ):
        buta(p, x, y - 4, 0.9, f)
    for x, y in (
        (44, 16),
        (0, 16),
        (88, 16),
        (22, 62),
        (66, 62),
        (44, 112),
        (0, 112),
        (88, 112),
    ):
        flower(p, x, y, 5.5, 5, 0.34)
    return p


def pome(p: Pen, x: float, y: float, r: float) -> None:
    """Draw a pomegranate."""
    p.poly(
        [
            (x - r * 0.35, y - r * 0.8),
            (x - r * 0.6, y - r * 1.55),
            (x - r * 0.22, y - r * 1.25),
            (x, y - r * 1.65),
            (x + r * 0.22, y - r * 1.25),
            (x + r * 0.6, y - r * 1.55),
            (x + r * 0.35, y - r * 0.8),
        ]
    )
    p.ell(x, y, r)
    p.poly(turn(petal(r * 1.5, r * 0.42), 0.25, x - r * 0.1, y + r * 0.75), 255)
    for a, b in (
        (-0.05, -0.35),
        (0.12, -0.05),
        (-0.02, 0.2),
        (0.17, -0.42),
        (-0.1, -0.08),
    ):
        p.ell(x + a * r + r * 0.05, y + b * r, r * 0.1)


@drawing
def hebrew() -> Pen:
    """Pomegranates."""
    p = Pen()
    p.line(bez((44, 140), (40, 100), (46, 60), (44, 8)), 2.4)
    for x, y, r, q in (
        (22, 42, 14, (44, 66)),
        (66, 70, 14, (43, 92)),
        (22, 104, 14, (42, 124)),
    ):
        p.line(bez(q, ((q[0] + x) / 2, q[1] - 4), (x, y + r)), 2)
        pome(p, x, y, r)
    for x, y, a in (
        (46, 40, 0.9),
        (46, 30, -0.9),
        (44, 12, 0.5),
        (44, 12, -0.6),
        (43, 80, -1.1),
        (42, 112, 1.2),
        (41, 128, 1.0),
        (41, 130, -1.2),
        (45, 56, 1.1),
    ):
        leaf(p, x, y, 19, 4.4, a)
    return p


@apart
@drawing
def swahili() -> Pen:
    """A kanga, with its saying: "welcome"."""
    p = Pen(bg=0)
    p.rect(3, 3, 85, 137, 255)
    p.rect(5, 5, 83, 135, 0)
    p.rect(17, 17, 71, 123, 255)
    for i in range(6):
        for y in (11, 129):
            p.ell(11 + i * 13.2, y, 3.6, c=255)
            p.ell(11 + i * 13.2, y, 1.6)
    for i in range(1, 9):
        for x in (11, 77):
            p.ell(x, 11 + i * 13.1, 3.6, c=255)
            p.ell(x, 11 + i * 13.1, 1.6)
    p.ring(44, 59, 24, 2)
    flower(p, 44, 59, 20, 8, 0.24)
    p.ell(44, 59, 5, c=255)
    p.ell(44, 59, 2.6)
    for i in range(8):
        a = i * math.pi / 4 + math.pi / 8
        p.ell(44 + 18 * math.sin(a), 59 - 18 * math.cos(a), 1.7)
    for x in (22, 66):
        for y in (22, 96):
            p.ell(x, y + 1, 2.6)
    p.rect(17, 103, 71, 104.6)
    p.text(44, 113.5, "KARIBU", 13)
    return p


@drawing
def afrikaans() -> Pen:
    """A protea."""
    p = Pen()
    _x, _y = 44, 62
    p.line([(44, 90), (44, 140)], 5)
    for d in (-1, 1):
        leaf(p, 44, 128, 38, 8, d * 0.95)
        leaf(p, 44, 110, 34, 7.5, d * 1.25)
    for R, w, n, sp in ((68, 9.5, 9, 1.05), (54, 9.5, 8, 0.85), (40, 8.5, 6, 0.6)):
        for i in range(n):
            a = (i / (n - 1) * 2 - 1) * sp
            pt = turn(petal(R, w), a, 44, 96)
            p.poly(pt, 0)
            p.poly(turn(petal(R - 7, w - 2.6), a, *turn([(0, -3)], a, 44, 96)[0]), 255)
            p.line(turn([(0, -R * 0.6), (0, -R * 0.82)], a, 44, 96), 1.3)
    p.poly([(26, 96), (30, 70), (44, 60), (58, 70), (62, 96), (52, 104), (36, 104)])
    for k in range(-4, 5):
        p.line([(44 + k * 2, 98), (44 + k * 3.1, 70 + abs(k) * 1.6)], 1, 255)
    return p


@apart
@drawing
def hawaiian() -> Pen:
    """The native yellow hibiscus."""
    p = Pen()
    for a in (-2.3, -0.75, 0.8, 2.4):
        leaf(p, 44, 66, 58, 13, a)
    leaf(p, 44, 90, 50, 12, math.pi)
    p.ell(44, 58, 31, c=255)
    for i in range(5):
        a = i * 2 * math.pi / 5
        sh = [
            (0, 0),
            (8, -8),
            (15, -20),
            (13, -29),
            (6, -33),
            (0, -31),
            (-6, -33),
            (-13, -29),
            (-15, -20),
            (-8, -8),
        ]
        p.poly(turn(sh, a, 44, 58), 0)
        p.poly(turn(sh, a, *turn([(0, -1.8)], a, 44, 58)[0], s=0.88), 255)
        for d in (-0.22, 0, 0.22):
            p.line(turn([(0, -9), (0, -22)], a + d, 44, 58), 1.1)
    p.ell(44, 58, 7)
    p.line(bez((44, 58), (56, 48), (62, 30)), 3.4, 255)
    p.line(bez((44, 58), (56, 48), (62, 30)), 2)
    for x, y in ((62, 28), (58, 31), (65, 32), (60, 36)):
        p.ell(x, y, 2)
    return p


@apart
@drawing
def maori() -> Pen:
    """A kiwi under a fern."""
    p = Pen()
    # a kiwi under a fern
    p.line(bez((2, 58), (30, 46), (60, 24), (84, 2)), 2)
    sp = bez((2, 58), (30, 46), (60, 24), (84, 2), n=13)
    for i, (x, y) in enumerate(sp[1:-1]):
        L = 20 - i * 1.25
        p.poly(turn(petal(L, 2.5), -0.35, x, y))
        p.poly(turn(petal(L, 2.5), 2.15, x, y))
    p.ell(50, 100, 29, 22)
    p.ell(26, 86, 11.5, 10.5)
    p.poly([(24, 77), (48, 79), (40, 108), (20, 94)])
    p.line(bez((18, 88), (8, 98), (3, 117)), 2.4)
    p.ell(22, 84, 1.8, c=255)
    for x in (46, 58):
        p.line([(x, 118), (x - 2, 133)], 3.4)
        p.line([(x - 9, 135), (x + 4, 135)], 2.4)
        p.line([(x - 2, 133), (x - 7, 130.5)], 1.6)
    for i in range(6):
        for j in range(3):
            x, y = 36 + i * 7 + (j % 2) * 3, 88 + j * 8
            if (x - 50) ** 2 / 29**2 + (y - 100) ** 2 / 22**2 < 0.72:
                p.line([(x, y), (x + 3.5, y + 4)], 1.1, 255)
    return p


@drawing
def ojibwe() -> Pen:
    """A loon by the wild rice."""
    p = Pen()
    # a loon on a lake with wild rice
    for x, t, b in ((70, 4, 84), (79, 18, 84), (61, 20, 84)):
        p.line(bez((x - 3, b), (x - 2, (t + b) / 2), (x + 2, t)), 1.6)
        for k in range(6):
            y = t + k * 4.6
            for d in (-1, 1):
                p.poly(turn(petal(9, 1.5), d * 0.5, x + 2 - k * 0.5, y + 8))
    p.line(bez((66, 84), (58, 66), (48, 58)), 1.6)
    p.line(bez((74, 84), (84, 66), (87, 54)), 1.6)
    p.ell(20, 56, 11, 9.5)
    p.poly([(11, 52), (-1, 57), (11, 61)])
    p.ell(18, 54, 2.2, c=255)
    p.ell(18, 54, 1)
    p.poly([(13, 62), (29, 60), (33, 82), (40, 90), (16, 98), (10, 86)])
    p.poly(
        [
            (10, 86),
            (24, 76),
            (50, 78),
            (72, 86),
            (86, 84),
            (78, 97),
            (62, 103),
            (24, 103),
            (12, 97),
        ]
    )
    for k in range(5):
        p.line([(13 + k * 3.6, 68), (13.4 + k * 3.6, 75)], 1.3, 255)
    p.poly([(11, 88), (16, 79), (22, 86), (26, 99), (14, 97)], 255)
    for i in range(7):
        for j in range(3):
            x, y = 32 + i * 6 + j * 2, 84 + j * 5
            if x < 74 - j * 4:
                p.rect(x - 1.3, y - 1.1, x + 1.3, y + 1.1, 255)
    p.rect(0, 103, 88, 104.6)
    for y, xs in (
        (111, ((4, 34), (44, 80))),
        (118, ((14, 50), (60, 84))),
        (125, ((2, 24), (34, 72))),
        (132, ((16, 44), (54, 86))),
    ):
        for a, b in xs:
            p.line([(x, y + 1.4 * math.sin(x / 3.5)) for x in range(a, b)], 1.6)
    return p


@art
def irish(h: int) -> Image.Image:
    """A plait: the strands turn back at the edges and go over and under."""
    p = Pen(tall=h)
    n, m = 6, 2 * round(h / 28)  # half crossings across and down
    sx, sy = WIDE / n, h / m

    def arm(i: int, j: int, dx: int, dy: int) -> list[Point]:
        x, y = i * sx, j * sy
        wall, floor = i + dx in (0, n), j + dy in (0, m)

        def at(a: float, b: float) -> Point:
            return x + dx * a, y + dy * b

        if wall and floor:
            return bez((x, y), at(sx * 0.95, sy * 0.95), at(sx - 6, sy - 6))
        if wall:
            side = sx - 6
            return bez(
                (x, y), at(sx * 0.75, sy * 0.6), at(side, sy * 0.75), at(side, sy)
            )
        if floor:
            low = sy - 6
            return bez((x, y), at(sx * 0.6, sy * 0.75), at(sx * 0.75, low), at(sx, low))
        return [(x, y), at(sx * 0.52, sy * 0.52)]

    for i in range(1, n):
        for j in range(1, m):
            if (i + j) % 2 == 0:
                continue
            ways = [((-1, 1), (1, -1)), ((-1, -1), (1, 1))]
            for one, other in ways if j % 2 == 0 else reversed(ways):
                path = arm(i, j, *one)[::-1] + arm(i, j, *other)[1:]
                q = [(x * K, y * K) for x, y in path]
                for wide, c in ((11.8, 255), (8.6, 0), (5, 255)):
                    p.d.line(q, fill=c, width=int(wide * K), joint="curve")
    return p.done()


@apart
@drawing
def welsh() -> Pen:
    """A lovespoon."""
    p = Pen()
    p.poly([(38, 34), (50, 34), (50, 104), (38, 104)])

    def heart(x, y, r, c, f=1):
        p.ell(x - r * 0.5, y - r * 0.3 * f, r * 0.56, c=c)
        p.ell(x + r * 0.5, y - r * 0.3 * f, r * 0.56, c=c)
        p.poly(
            [
                (x - r * 1.0, y - r * 0.05 * f),
                (x + r * 1.0, y - r * 0.05 * f),
                (x, y + r * 1.1 * f),
            ],
            c,
        )

    heart(44, 20, 22, 0)
    heart(44, 19.5, 14.5, 255)
    heart(44, 19, 7.5, 0)
    # a twist in the handle
    p.rect(30, 48, 58, 86, 0)
    p.rect(33, 51, 55, 83, 255)
    y = [51 + i * 0.5 for i in range(65)]
    for o in (0, math.pi):
        p.line([(44 + 8 * math.sin((t - 51) / 32 * 2 * math.pi + o), t) for t in y], 4)
    p.ell(44, 116, 19, 24)
    p.ell(44, 115, 14.5, 19, c=255)
    for i in range(3):
        p.line(
            bez(
                (34 + i * 2, 108 + i * 5), (40 + i, 102 + i * 4), (50 - i, 102 + i * 4)
            ),
            1.1,
        )
    for d in (-1, 1):
        p.poly(turn([(0, 0), (7, -7), (14, 0), (7, 7)], 0, 44 + d * 21 - 7, 67))
        p.ell(44 + d * 21, 67, 2.2, c=255)
    return p


@apart
@drawing
def catalan() -> Pen:
    """Flower tiles from Barcelona's pavements."""
    p = Pen()
    for r in range(3):
        for c in range(2):
            x, y = c * 44 + 22, r * 46.67 + 23.3
            p.rect(x - 20.5, y - 21.8, x + 20.5, y + 21.8)
            p.rect(x - 18.8, y - 20.1, x + 18.8, y + 20.1, 255)
            p.ring(x, y, 17, 1.6)
            for i in range(4):
                a = i * math.pi / 2 + math.pi / 4
                p.ell(*turn([(0, -9)], a, x, y)[0], 6)
                p.line(turn([(0, -10), (0, -16)], a, x, y), 1.5, 255)
            p.ell(x, y, 4, c=255)
            p.ell(x, y, 2.6)
    return p


@apart
@drawing
def latvian() -> Pen:
    """Auseklis, the morning star."""
    # Auseklis, the morning star, drawn as one line, between zigzags
    p = Pen()

    def aus(x, y, r, t):
        k = r * 0.5
        for i in range(4):
            a = i * math.pi / 2
            p.line(turn([(-k, -k), (-k, -r), (0, -k), (k, -r), (k, -k)], a, x, y), t)
        for i in range(4):
            a = i * math.pi / 2
            p.line(turn([(0, -k), (k, 0)], a, x, y), t)
            p.line(turn([(k, -k), (-k, k)], a, x, y), t)
        p.poly([(x - 4, y), (x, y - 4), (x + 4, y), (x, y + 4)])

    aus(44, 70, 34, 4)
    for y, _f in ((8, 1), (17, 1), (123, 1), (132, 1)):
        p.line([(i * 11, y + (5 if i % 2 else -5)) for i in range(9)], 3)
    return p


@repeats(2 * TALL / 3)
def estonian() -> Pen:
    """Haapsalu lace: lily of the valley in a net."""
    p = Pen()
    for row in range(-1, 4):
        for column in range(-1, 3):
            x, y = column * 44 + row % 2 * 22, row * TALL / 3 + 23
            for d in (-1, 1):
                p.line([(x, y - 46), (x + d * 22, y)], 1.3)
                p.line([(x, y - 40), (x + d * 19, y)], 1)
            p.line([(x, y - 18), (x, y + 24)], 1.5)
            p.ell(x, y - 20, 3)
            for i in range(3):
                for d in (-1, 1):
                    u, v = x + d * (7 + i * 2), y - 10 + i * 10
                    p.line(bez((x, v + 6), (x + d * 4, v + 1), (u, v)), 1.2)
                    p.ell(u, v, 3)
    return p


@drawing
def albanian() -> Pen:
    """The two-headed eagle."""
    p = Pen()

    def both(pts, c=0):
        for d in (-1, 1):
            p.poly([(44 + d * x, y) for x, y in pts], c)

    # head, neck and wing, mirrored
    both(
        [
            (0, 48),
            (3, 40),
            (6, 28),
            (5, 19),
            (9, 12),
            (16, 10),
            (21, 14),
            (28, 19),
            (21, 20),
            (24, 25),
            (18, 23),
            (15, 27),
            (14, 36),
            (16, 44),
            (12, 60),
            (0, 64),
        ]
    )
    for d in (-1, 1):
        p.ell(44 + d * 14, 15, 1.5, c=255)
    both(
        [
            (8, 46),
            (20, 36),
            (30, 24),
            (36, 16),
            (42, 8),
            (43, 20),
            (42, 30),
            (44, 40),
            (41, 46),
            (43, 58),
            (38, 62),
            (39, 74),
            (33, 75),
            (32, 86),
            (26, 84),
            (24, 93),
            (18, 86),
            (10, 80),
        ]
    )
    for a, b in (
        ((20, 48), (38, 30)),
        ((20, 56), (39, 48)),
        ((20, 63), (35, 62)),
        ((18, 70), (30, 74)),
        ((15, 76), (23, 83)),
    ):
        for d in (-1, 1):
            p.line([(44 + d * a[0], a[1]), (44 + d * b[0], b[1])], 1.5, 255)
    both([(0, 50), (11, 58), (12, 80), (8, 96), (0, 102)])
    both(
        [
            (5, 92),
            (12, 96),
            (20, 102),
            (24, 99),
            (23, 105),
            (28, 107),
            (22, 109),
            (23, 114),
            (17, 109),
            (8, 103),
        ]
    )
    both([(0, 98), (5, 104), (10, 122), (6, 120), (5, 130), (1.5, 124), (0, 137)])
    for y in (108, 115):
        p.line([(40.5, y), (41.5, y + 9)], 1.2, 255)
        p.line([(47.5, y), (46.5, y + 9)], 1.2, 255)
    return p


def star5(p: Pen, x: float, y: float, r: float, c: int = 0, a: float = 0) -> None:
    """Draw a five-pointed star."""
    p.poly(
        [
            (
                x + r * (1 if i % 2 == 0 else 0.382) * math.sin(a + i * math.pi / 5),
                y - r * (1 if i % 2 == 0 else 0.382) * math.cos(a + i * math.pi / 5),
            )
            for i in range(10)
        ],
        c,
    )


@apart
@drawing
def esperanto() -> Pen:
    """The green star, and the globe."""
    # the green star over a globe: a language for everywhere
    p = Pen()
    star5(p, 44, 40, 38)
    p.ell(44, 104, 33)
    p.ell(44, 104, 31, c=255)
    for k in (11, 22):
        p.ring(44, 104, k, 1.3, ry=32)
    p.line([(44, 72), (44, 136)], 1.3)
    p.line([(12, 104), (76, 104)], 1.3)
    for y in (88, 120):
        p.line([(16.5, y), (71.5, y)], 1.3)
    return p


@drawing
def haitian() -> Pen:
    """A tap-tap with a full roof."""
    p = Pen()
    # a tap-tap, painted all over, with a full roof
    p.rect(6, 54, 82, 116)
    p.rect(9, 57, 79, 113, 255)
    p.poly([(2, 46), (86, 46), (84, 55), (4, 55)])
    for i in range(7):
        p.poly([(6 + i * 11.2, 49), (11 + i * 11.2, 49), (8.5 + i * 11.2, 53)], 255)
    p.rect(14, 62, 74, 84)
    p.rect(16, 64, 72, 82, 255)
    p.rect(43, 62, 45, 84)
    p.ell(30, 76, 4.4)
    p.poly([(23, 83), (25, 79), (35, 79), (37, 83)])
    p.ell(58, 76, 4.4)
    p.poly([(51, 83), (53, 79), (63, 79), (65, 83)])
    for x in (19, 69):
        p.ell(x, 98, 6.4)
        p.ell(x, 98, 4.2, c=255)
        p.ell(x, 98, 1.8)
    p.rect(29, 90, 59, 106)
    for k in range(5):
        p.rect(31.5 + k * 5.4, 92, 34 + k * 5.4, 104, 255)
    for x in (12, 76):
        p.poly([(x, 86), (x + 2.5, 89), (x, 92), (x - 2.5, 89)])
    p.rect(3, 113, 85, 119)
    for i in range(8):
        p.poly(
            [
                (6 + i * 10.4, 116),
                (9 + i * 10.4, 113.6),
                (12 + i * 10.4, 116),
                (9 + i * 10.4, 118.4),
            ],
            255,
        )
    p.rect(11, 119, 25, 132)
    p.rect(63, 119, 77, 132)
    # sacks, a basket and bananas on the roof
    p.ell(20, 37, 13, 9)
    p.ell(20, 37, 11, 7, c=255)
    p.line([(20, 30), (20, 44)], 1.2)
    p.poly([(34, 30), (58, 30), (54, 46), (38, 46)])
    for y in (34, 38, 42):
        p.line([(37, y), (55, y)], 1.2, 255)
    for x, y in ((39, 26), (46, 23), (53, 26), (43, 20), (50, 19)):
        p.ell(x, y, 4.4)
        p.ell(x - 1, y - 1, 1.2, c=255)
    p.ell(71, 38, 12, 8)
    p.ell(71, 38, 10, 6, c=255)
    p.line([(64, 33), (72, 43)], 1.2)
    p.line([(70, 32), (78, 42)], 1.2)
    p.line([(5, 45), (5, 28)], 1.6)
    p.line([(83, 45), (83, 28)], 1.6)
    return p


@drawing
def australian() -> Pen:
    """A kangaroo sign."""
    p = Pen()
    p.rect(41, 84, 47, 140)
    s = 43
    p.poly([(44, 1), (44 + s, 44), (44, 87), (44 - s, 44)])
    p.poly([(44, 5), (44 + s - 4, 44), (44, 83), (44 - s + 4, 44)], 255)
    p.line([(44, 9), (79, 44), (44, 79), (9, 44), (44, 9)], 1.4)
    p.glyph(44, 45, "\U0001f998", 44)
    p.rect(14, 95, 74, 125)
    p.rect(16, 97, 72, 123, 255)
    p.text(44, 104.5, "NEXT", 13)
    p.text(44, 116.5, "5 km", 13)
    return p


def tudor(p: Pen, x: float, y: float, r: float) -> None:
    """Draw a Tudor rose."""
    for i in range(5):
        a = i * 2 * math.pi / 5 + math.pi / 5
        p.poly(turn(petal(r * 0.98, r * 0.13), a, x, y))
    for i in range(5):
        a = i * 2 * math.pi / 5
        X, Y = turn([(0, -r * 0.6)], a, x, y)[0]
        p.ell(X, Y, r * 0.37)
    p.ell(x, y, r * 0.5)
    for i in range(5):
        a = i * 2 * math.pi / 5 + math.pi / 5
        X, Y = turn([(0, -r * 0.32)], a, x, y)[0]
        p.ell(X, Y, r * 0.25, c=0)
        p.ell(X, Y, r * 0.21, c=255)
    p.ell(x, y, r * 0.24, c=255)
    p.ell(x, y, r * 0.17)


@apart
@drawing
def shakespeare() -> Pen:
    """A Tudor rose and a quill."""
    p = Pen()
    tudor(p, 31, 31, 30)
    # a quill in an inkwell
    p.poly([(16, 116), (50, 116), (56, 138), (10, 138)])
    p.rect(22, 109, 44, 117)
    p.rect(15, 123, 51, 124.6, 255)
    q = bez((33, 112), (40, 92), (58, 70), (84, 46))
    p.poly(
        bez((42, 97), (38, 82), (58, 58), (87, 42))
        + bez((87, 42), (86, 66), (66, 88), (42, 97))
    )
    p.line(q[:8], 2.2)
    p.line(q[7:23], 1.5, 255)
    for t, d in ((10, 1), (13, 1), (16, 1), (12, -1), (15, -1)):
        x, y = q[t]
        p.line([(x, y), (x + (11 if d > 0 else 1), y - (1 if d > 0 else 12))], 1.2, 255)
    return p


@apart
@drawing
def anchor() -> Pen:
    """An anchor."""
    p = Pen()
    x = 44
    p.ring(x, 14, 11, 4.5)
    p.rect(x - 4, 24, x + 4, 122)
    p.rect(x - 24, 33, x + 24, 40)
    p.ell(x - 24, 36.5, 5)
    p.ell(x + 24, 36.5, 5)
    o = [
        (x + 38 * math.cos(t), 92 + 36 * math.sin(t))
        for t in [math.pi * (0.02 + i / 40 * 0.96) for i in range(41)]
    ]
    p.line(o, 8)
    for d in (-1, 1):
        p.poly([(x + d * 43, 76), (x + d * 44, 100), (x + d * 26, 93)])
    p.poly([(x - 7, 124), (x + 7, 124), (x, 137)])
    return p


@drawing
def sunrise() -> Pen:
    """A sunrise."""
    p = Pen()
    x, y = 44, 96
    for i in range(13):
        a = (i - 6) * math.pi / 12 * 1.0
        L = 150
        p.poly(
            [
                (x + 30 * math.sin(a), y - 30 * math.cos(a)),
                (x + L * math.sin(a - 0.062), y - L * math.cos(a - 0.062)),
                (x + L * math.sin(a + 0.062), y - L * math.cos(a + 0.062)),
            ]
        )
    p.ell(x, y, 33, c=255)
    p.ell(x, y, 29)
    p.ell(x, y, 26.4, c=255)
    for d in (-1, 1):
        p.line(bez((x + d * 13, y - 9), (x + d * 9, y - 13), (x + d * 5, y - 9)), 2)
    p.line(bez((x - 10, y - 3), (x, y + 6), (x + 10, y - 3)), 2)
    p.rect(0, 102, 88, 140, 255)
    p.poly([*bez((-2, 112), (20, 92), (50, 104), (90, 108)), (90, 140), (-2, 140)])
    p.line(bez((-2, 122), (24, 104), (56, 114), (90, 116)), 1.8, 255)
    p.line(bez((-2, 132), (30, 116), (60, 126), (90, 126)), 1.8, 255)
    return p


@drawing
def mountain() -> Pen:
    """A mountaintop."""
    p = Pen()
    p.ell(66, 30, 15)
    p.ell(66, 30, 12.6, c=255)
    for i in range(12):
        a = i * math.pi / 6
        p.line(
            [
                (66 + 18 * math.sin(a), 30 - 18 * math.cos(a)),
                (66 + 23 * math.sin(a), 30 - 23 * math.cos(a)),
            ],
            1.8,
        )
    p.poly([(-6, 140), (38, 42), (60, 92), (68, 82), (96, 140)])
    p.poly([(38, 42), (26, 69), (32, 66), (36, 74), (41, 65), (46, 72), (49, 67)], 255)
    p.line([(38, 42), (26, 69)], 1.8)
    p.line([(38, 42), (49, 67)], 1.8)
    p.line([(38, 43), (38, 18)], 2)
    p.poly([(38, 18), (56, 23), (38, 29)])
    for a, b, c in (
        (20, 96, 10),
        (44, 96, 14),
        (34, 112, 16),
        (66, 104, 9),
        (8, 122, 12),
        (58, 122, 12),
        (80, 126, 8),
    ):
        p.line([(a, b), (a + c * 0.55, b + c)], 1.6, 255)
    return p


@apart
@art
def roman(h: int) -> Image.Image:
    """A doorstep mosaic: SALVE, and a twist of two strands."""
    p = Pen(tall=h)
    low_edge = h - 29  # the sign goes below

    def strand(side: int, top: float, low: float) -> None:
        turns = [
            (44 + side * 16 * math.sin((y / 2 - 15) / 24 * math.pi), y / 2)
            for y in range(int(top * 2), int(low * 2) + 1)
        ]
        for wide, c in ((16, 255), (10, 0)):
            q = [(x * K, y * K) for x, y in turns]
            p.d.line(q, fill=c, width=wide * K, joint="curve")

    p.rect(15, 15, 73, low_edge, 255)
    strand(1, 0, h - 15)
    strand(-1, 0, h - 15)
    for i, y in enumerate(range(15, h - 20, 24)):
        strand(1 if i % 2 else -1, y - 9, y + 9)
    for left, top, right, low, c in (
        (0, 0, 88, 8, 0), (8, 8, 80, 11, 255), (11, 11, 77, 15, 0),
        (0, 0, 8, h, 0), (8, 8, 11, h - 8, 255), (11, 11, 15, h - 11, 0),
        (80, 0, 88, h, 0), (77, 8, 80, h - 8, 255), (73, 11, 77, h - 11, 0),
        (8, h - 11, 80, h - 8, 255), (0, h - 8, 88, h, 0),
    ):  # fmt: skip
        p.rect(left, top, right, low, c)
    im = p.done()
    for y in range(h):  # the joints between the stones
        for x in range(WIDE):
            if x % 4 == 3 or y % 4 == 3:
                im.putpixel((x, y), 255)
    sign = Pen(tall=h)
    sign.rect(11, low_edge, 77, h - 11)
    sign.text(44, h - 19.5, "SALVE", 19, 255)
    im.paste(sign.done().crop((11, low_edge, 77, h - 11)), (11, low_edge))
    return im


@drawing
def space() -> Pen:
    """A ringed planet."""
    # deep space: a ringed planet and stars
    p = Pen(bg=0)
    r = random.Random(5)
    for _ in range(60):
        x, y = r.random() * 88, r.random() * 140
        p.ell(x, y, r.choice((0.6, 0.6, 0.9)), c=255)
    for x, y, s in ((16, 18, 9), (70, 112, 8), (24, 122, 5.5), (72, 22, 5)):
        for i in range(4):
            p.poly(turn(petal(s, s * 0.12), i * math.pi / 2, x, y), 255)
    p.ell(44, 66, 26, c=0)
    p.ell(44, 66, 22, c=255)
    for y, a in ((56, 18), (66, 21), (75, 19)):
        p.line(bez((44 - a, y), (44, y + 5), (44 + a, y - 1)), 1.7)
    ring = [
        (40 * math.cos(t), 9 * math.sin(t))
        for t in [i * math.pi / 40 for i in range(81)]
    ]
    front = turn(ring[:41], -0.35, 44, 66)
    p.line(front, 7, 0)
    p.line(front, 3.4, 255)
    back = turn(ring[40:], -0.35, 44, 66)
    b2 = [q for q in back if math.hypot(q[0] - 44, q[1] - 66) > 24]
    k = max(range(1, len(b2)), key=lambda i: math.dist(b2[i], b2[i - 1]))
    p.line(b2[:k], 3.4, 255)
    p.line(b2[k:], 3.4, 255)
    return p
