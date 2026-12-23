"""One-pixel vector pens for the KOSDIC 1.1 converter's saved views."""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from itertools import pairwise, product
from typing import TYPE_CHECKING

from ._ir_geometry import UnsupportedGeometry, _crossings, _principal_axes
from ._svg_common import _n
from ._svg_viewer import DOT_LIMIT, ViewerWindow, hatch_loops
from .drawing import XY, Arc, Circle, Curve, Ellipse, Fill, HatchLine, Line, Polyline

if TYPE_CHECKING:
    from ._preview_fit import PreviewFit

Pixel = tuple[int, int]


def pen_bias(dx: int, dy: int) -> float:
    """Offset a strip to break exact half-pixel ties on the converter grid.

    With d major-axis steps in the reduced slope, only even d can
    produce a tie. A shift of 1/(2d) then selects one side without
    reaching any other pixel centre (at least 1/d away).
    """
    if not dx or not dy:
        return 0.0
    common = math.gcd(dx, dy)
    d = max(abs(dx), abs(dy)) // common
    if d % 2:
        return 0.0
    # Empirical tie conventions. Unit rises prefer the upper row.
    # Steep binary slopes prefer the right column. Other slopes can
    # depend on the direction of the saved stroke.
    if abs(dx) >= abs(dy):
        higher = dy > common
    else:
        higher = d & (d - 1) == 0 or (dx < 0 and dy < 0)
    return (0.5 if higher else -0.5) / d


# Bound the work per stroke even for lines extending far off the page.
_MAX_PEN_STEPS = 256


def _spans(n: int, rise: int, bias: float) -> Iterator[tuple[int, int, float]]:
    """Keep both strip edges clear of pixel centres despite SVG rounding.

    Near a halfway position, move 1/32 pixel away from the boundary.
    A point at least 1/16 pixel away remains on its original side. Only
    split when the required direction changes, between adjacent columns.
    """
    start = 0
    shift = 0.0
    if 20 * math.gcd(n, rise) < n <= _MAX_PEN_STEPS:
        # In units of 1/(2n) the tie bias is integral. Shorter reduced
        # slopes leave over 1/64 pixel even after rounding the edges
        # (1/40 - 1/128 > 1/64).
        phase = round(2 * n * bias)
        for j in range(1, n):
            delta = (2 * j * rise + phase) % (2 * n) - n
            if 8 * abs(delta) >= n:
                continue
            towards = math.copysign(1 / 32, delta)
            if shift and towards != shift:
                yield start, j, shift
                start = j
            shift = towards
    yield start, n + 1, shift


def _strip(a: Pixel, b: Pixel) -> str:
    """Cover one row per column (or one column per row), including both ends.

    A Euclidean one-pixel SVG stroke grows wider on a diagonal. Use a
    parallelogram with a vertical or horizontal cross section of one pixel.
    All pieces wind the same way so overlaps and reversals stay filled.
    """
    x, y = a
    u, v = b
    if x == u or y == v:
        width, height = abs(u - x) + 1, abs(v - y) + 1
        return f"M{min(x, u)} {min(y, v)}h{width}v{height}h{-width}Z"
    bias = pen_bias(u - x, v - y)
    steep = abs(x - u) < abs(y - v)
    if steep:
        x, y, u, v = y, x, v, u
    if x > u:
        x, y, u, v = u, v, x, y
    n, rise = u - x, v - y
    slope = rise / n
    parts = []
    for lo, hi, shift in _spans(n, rise, bias):
        left = (lo - 0.5) * slope + bias + shift
        right = (hi - 0.5) * slope + bias + shift
        if n <= _MAX_PEN_STEPS:
            # Use an explicit subpixel grid instead of relying on a
            # browser's rounding of fractional edge coordinates.
            left, right = round(left * 64) / 64, round(right * 64) / 64
        left += y
        right += y
        if steep:
            parts.append(f"M{_n(left)} {x + lo}h1L{_n(right + 1)} {x + hi}h-1Z")
        else:
            parts.append(
                f"M{x + lo} {_n(left)}L{x + hi} {_n(right)}v1L{x + lo} {_n(left + 1)}Z"
            )
    return "".join(parts)


def strips(points: tuple[Pixel, ...]) -> str:
    """Join the outlines of adjacent device segments with nonzero winding."""
    return "".join(_strip(a, b) for a, b in pairwise(points))


def arc_segments(sweep: float, per_turn: int) -> int:
    return max(1, math.floor(abs(sweep) * per_turn / math.tau + 0.5))


def ellipse_axes(grid: ViewerWindow, curve: Ellipse) -> tuple[XY, XY, float] | None:
    """Project the source parameter axes and bound the error of a chord.

    After a nonuniform insertion the two axes can be oblique. Their
    largest individual length can underestimate the maximum stretch.
    Use the principal axes only for bounds, preserving phase and sense.
    """
    if not math.isfinite(curve.start_param) or not 0 < abs(curve.sweep) <= math.tau:
        return None
    sx, sy = grid.pixel_scale
    a, b = curve.axis_x
    c, d = curve.axis_y
    u = a * grid.zoom, b * grid.zoom
    v = c * grid.zoom, d * grid.zoom
    try:
        major, ratio, _, _ = _principal_axes(u, v)
    except UnsupportedGeometry:
        return None
    scale = math.hypot(*major)
    radius = scale * max(sx, sy)
    if not 5 <= radius <= 4096 or scale * ratio * min(sx, sy) < 1:
        return None
    return (u[0] * sx, -u[1] * sy), (v[0] * sx, -v[1] * sy), radius


def ellipse_pen(grid: ViewerWindow, curve: Ellipse) -> str | None:
    """Estimate the equal parameter steps of R15 elliptical hairlines."""
    axes = ellipse_axes(grid, curve)
    if not axes:
        return None
    (a, b), (c, d), radius = axes
    # Saved ellipses can have an odd number of segments. The observed
    # lower limit is 33 per turn, with a sagitta near 0.095 device pixels
    # for larger ellipses. Do not round the count to whole quadrants.
    turn = abs(curve.sweep)
    count = max(
        arc_segments(turn, 33), math.ceil(0.5 * turn / math.acos(1 - 0.095 / radius))
    )
    x, y = grid.pixel_position(curve.center)
    if count > min(104, grid.remaining_chords) or not (
        abs(x) < 2**30 and abs(y) < 2**30
    ):
        return None
    grid.remaining_chords -= count
    points = []
    for i in range(count + 1):
        angle = curve.start_param + curve.sweep * i / count
        cs, sn = math.cos(angle), math.sin(angle)
        points.append(
            (
                math.floor(x + (a * cs + c * sn) + 1e-8),
                math.floor(y + (b * cs + d * sn) + 1e-8),
            )
        )
    if turn == math.tau:
        points[-1] = points[0]
    return strips(tuple(points))


def circular_pen(
    grid: ViewerWindow,
    curve: Circle | Arc,
    spans: list[tuple[float, float]] | None = None,
) -> str | None:
    """Stroke one turn or its visible intervals on the converter grid.

    In the R15 thumbnails the observed full turns generally use the fewest
    whole steps per quadrant with a sagitta below a tenth of a pixel.
    Apply the same rule to individual dashes. A gap must never be bridged
    by a chord, even when both marks belong to the same quadrant.
    """
    start, sweep = (
        (curve.start_angle, curve.sweep) if isinstance(curve, Arc) else (0.0, math.tau)
    )
    r = curve.radius * grid.zoom
    radius = r * max(grid.pixel_scale)
    if (
        not 0 < abs(sweep) <= math.tau + 1e-7
        or not math.isfinite(start)
        or not 1 < 2 * radius * math.sin(math.pi / 8)
        or radius * (1 - math.cos(math.pi / 104)) > 0.1
    ):
        return None
    quadrant = math.ceil((math.pi / 4) / math.acos(1 - 0.1 / radius))
    x, y = grid.pixel_position(curve.center)
    if not (abs(x) < 2**31 and abs(y) < 2**31):
        return None
    rx, ry = (r * v for v in grid.pixel_scale)

    def pixel(angle: float) -> Pixel:
        u = math.floor(x + rx * math.cos(angle) + 1e-8)
        v = math.floor(y - ry * math.sin(angle) + 1e-8)
        return u, v

    length = curve.radius * abs(sweep)
    if not 0 < length < math.inf:
        return None
    if spans is None:
        spans = [(0.0, length)]
    paths = []
    for left, right in spans:
        angle = start + sweep * (left / length)
        turn = sweep * ((right - left) / length)
        count = arc_segments(turn, 4 * quadrant)
        if (
            count > grid.remaining_chords
            or radius * (1 - math.cos(0.5 * turn / count)) > 0.5
        ):
            return None
        grid.remaining_chords -= count
        points = [pixel(angle + i * turn / count) for i in range(count + 1)]
        if isinstance(curve, Circle) and left == 0 and right == length:
            points[-1] = points[0]
        paths.append(strips(tuple(points)))
    return "".join(paths)


def dashed_curve(
    grid: ViewerWindow,
    curve: Circle | Arc,
    values: tuple[float, ...],
    fit: PreviewFit | None,
) -> tuple[str, bool] | None:
    """Lay out dashes by arc length before approximating the visible parts."""
    sweep = abs(curve.sweep) if isinstance(curve, Arc) else math.tau
    length = curve.radius * sweep
    spans = _dash_spans(grid, length, values, closed=sweep == math.tau)
    if not spans:
        return None
    if fit and spans == [(0.0, length)] and (points := fit.fine_curve(curve)):
        return strips(points), True
    path = circular_pen(grid, curve, spans)
    return (path, False) if path else None


def _disk(fill: Fill) -> Circle | Arc | None:
    """A single disk can be encoded as two consecutive half turns."""
    if not fill.solid or not fill.closed or len(fill.loops) != 1:
        return None
    (loop,) = fill.loops
    if len(loop) not in (1, 2):
        return None
    a = loop[0].geometry
    if len(loop) == 1:
        if isinstance(a, Circle) or (
            isinstance(a, Arc) and math.isclose(abs(a.sweep), math.tau)
        ):
            return a
        return None
    b = loop[1].geometry
    if (
        isinstance(a, Arc)
        and isinstance(b, Arc)
        and math.isclose(abs(a.sweep), math.pi)
        and math.isclose(a.sweep, b.sweep)
        and math.isclose(a.radius, b.radius)
        and math.dist(a.center, b.center) <= 1e-6 * a.radius
        and math.isclose(math.cos(a.start_angle - b.start_angle), -1.0)
    ):
        return a
    return None


def round_mark(grid: ViewerWindow, mark: Fill | Circle) -> str | None:
    """Cover the eight sampled rim positions of a tiny circular mark.

    Below one pixel per chord, consecutive points are already neighbours.
    A geometric SVG fill can otherwise fade almost to white. Fill the span
    between the rim pixels only for a solid disk, preserving hollow centres.
    """
    if grid.pixel_scale == (1.0, 1.0):
        return None
    curve = _disk(mark) if isinstance(mark, Fill) else mark
    if curve is None:
        return None
    r = grid.zoom * curve.radius
    if not 0 < 2 * r * max(grid.pixel_scale) * math.sin(math.pi / 8) <= 1:
        return None
    x, y = grid.pixel_position(curve.center)
    if not (abs(x) < 2**31 and abs(y) < 2**31):
        return None
    rx, ry = (r * v for v in grid.pixel_scale)
    angle = curve.start_angle if isinstance(curve, Arc) else 0.0
    rim: dict[int, set[int]] = {}
    for i in range(8):
        a = angle + i * math.pi / 4
        u = math.floor(x + rx * math.cos(a) + 1e-8)
        v = math.floor(y - ry * math.sin(a) + 1e-8)
        rim.setdefault(v, set()).add(u)
    if isinstance(mark, Fill):
        return "".join(_strip((min(xs), v), (max(xs), v)) for v, xs in rim.items())
    return "".join(_strip((u, v), (u, v)) for v, xs in rim.items() for u in sorted(xs))


def _band(a: Pixel, b: Pixel, c: Pixel, d: Pixel) -> str:
    """Cover both boundaries and the space between diagonal strips."""
    edges = _strip(a, b)
    if (a, b) == (d, c):
        return edges
    edges += _strip(c, d)
    if (a[0] == d[0] and b[0] == c[0]) or (a[1] == d[1] and b[1] == c[1]):
        return edges
    # Opposite corners of a pixel can lie on different diagonal strips.
    # Fill between their centres with the same winding as both strips.
    area = (c[0] - a[0]) * (d[1] - b[1]) - (c[1] - a[1]) * (d[0] - b[0])
    if not area:
        return edges
    corners = (a, b, c, d) if area > 0 else (d, c, b, a)
    return edges + "M" + "L".join(f"{x + 0.5} {y + 0.5}" for x, y in corners) + "Z"


def narrow_band(grid: ViewerWindow, curve: Curve, width: float) -> str | None:
    """Quantise both edges of a constant-width strip independently.

    Even a fraction of a pixel can straddle two rows. Keep wider and
    tapered outlines in drawing coordinates.
    """
    if grid.pixel_scale == (1.0, 1.0):
        return None
    scale = grid.zoom * max(grid.pixel_scale)
    if not 0 < width * scale <= 1:
        return None

    def pixel(p: XY) -> Pixel:
        x, y = grid.pixel_position(p)
        return math.floor(x + 1e-8), math.floor(y + 1e-8)

    def local(p: XY) -> bool:
        return all(abs(v) < 2**31 for v in grid.pixel_position(p))

    half = width / 2
    if isinstance(curve, Arc):
        # A 15 degree step keeps the sagitta of a small rounded corner
        # below 0.08 pixels. Exclude diameter-wide dots and large arcs.
        if (
            curve.radius <= half
            or curve.radius * scale > 8
            or not 0 < abs(curve.sweep) <= math.pi
            or not local(curve.center)
        ):
            return None
        count = math.ceil(abs(curve.sweep) / (math.pi / 12))
        x, y = curve.center

        def section(angle: float) -> tuple[Pixel, Pixel]:
            u, v = math.cos(angle), math.sin(angle)
            r = curve.radius
            return (
                pixel((x + (r - half) * u, y + (r - half) * v)),
                pixel((x + (r + half) * u, y + (r + half) * v)),
            )

        steps = (curve.start_angle + curve.sweep * i / count for i in range(count + 1))
        return "".join(
            _band(a, b, c, d) for (a, d), (b, c) in pairwise(map(section, steps))
        )
    if not isinstance(curve, (Line, Polyline)):
        return None
    parts = []
    for p, q in pairwise(_vertices(curve)):
        length = math.dist(p, q)
        if not length:
            continue
        if not math.isfinite(length) or not local(p) or not local(q):
            return None
        dx, dy = (q[1] - p[1]) / length * half, (p[0] - q[0]) / length * half
        parts.append(
            _band(
                pixel((p[0] - dx, p[1] - dy)),
                pixel((q[0] - dx, q[1] - dy)),
                pixel((q[0] + dx, q[1] + dy)),
                pixel((p[0] + dx, p[1] + dy)),
            )
        )
    return "".join(parts) or None


def end_dash(length: float, dash: float, gap: float) -> float:
    """Length of the first and last marks on a centred dash run."""
    period = dash + gap
    first = (dash + length % period) / 2
    # A single gap can have two extended end strokes. For longer
    # segments add a gap instead of exceeding the nominal dash length.
    return first - period / 2 if first > dash and length >= 2 * period else first


def _dotted(grid: ViewerWindow, values: tuple[float, ...]) -> bool:
    return len(values) == 2 and 0 < values[0] * grid.zoom < 0.05 and values[1] < 0


def _dash_spans(
    grid: ViewerWindow,
    length: float,
    values: tuple[float, ...],
    *,
    closed: bool = False,
    straight: bool = False,
) -> list[tuple[float, float]] | None:
    """Visible intervals along the original line or arc, in drawing units."""
    if (
        len(values) not in (2, 4, 6)
        or not all(v > 0 for v in values[::2])
        or not all(v < 0 for v in values[1::2])
    ):
        return None
    period = sum(map(abs, values))
    dot = _dotted(grid, values)
    if (
        not math.isfinite(period)
        or not 0 < length / period <= 1024
        or (len(values) == 2 and not dot and values[0] < -values[1])
    ):
        return None
    if period * grid.zoom < 1:
        # The gaps disappear below one pixel per repeat. Preserve the
        # round caps of mixed dot patterns with the ordinary SVG pen.
        if any(on < -off * 0.05 for on, off in zip(values[::2], values[1::2])):
            return None
        return [(0.0, length)]
    dash = values[0]
    if closed:
        # Keep a gap at the seam. The first mark starts at the original
        # start angle, even for a clockwise full turn.
        if len(values) != 2:
            return None
        count = math.floor(length / period + 0.5)
        if not count:
            return [(0.0, length)]
        if count > grid.remaining_dashes:
            return None
        grid.remaining_dashes -= count
        step = length / count
        mark = 0.0 if dot else step * (dash / period)
        return [(j * step, j * step + mark) for j in range(count)]
    # Use the same quotient for both the number of complete repeats and
    # the remainder. For instance 8 / 0.8 is 10, but 8 % 0.8 is almost 0.8.
    repeats = math.floor(length / period)
    remainder = max(0.0, length - repeats * period)
    if straight and dot:
        # A straight dotted line marks both endpoints even when its length
        # is shorter than the gap. Centre the intervening points.
        count = max(1, repeats)
        if count + 1 > grid.remaining_dashes:
            return None
        grid.remaining_dashes -= count + 1
        dots = [remainder / 2 + j * period for j in range(1, count)]
        return [(t, t) for t in (0.0, *dots, length)]
    if not repeats:
        return [(0.0, length)]

    # An open arc, including a dotted arc, has two visible end strokes.
    # In a chain line the shorter marks remain between the long ones.
    if len(values) == 2 and not dot:
        first = end_dash(length, dash, -values[1])
        repeats = round((length - 2 * first) / period + dash / period)
    else:
        first = (dash + remainder) / 2
    count = repeats * (len(values) // 2) + 1
    if count > grid.remaining_dashes:
        return None
    grid.remaining_dashes -= count
    spans = []
    middle = tuple(zip(values[1:-1:2], values[2::2]))
    start = 0.0
    for j in range(repeats):
        end = first + j * period
        spans.append((start, end))
        for gap, mark in middle:
            start = end - gap
            end = start + mark
            spans.append((start, end))
        start = end - values[-1]
    spans.append((start, length))
    return spans


def _dashes(
    grid: ViewerWindow, points: tuple[XY, ...], values: tuple[float, ...]
) -> list[tuple[XY, XY]] | None:
    """Split a pattern in drawing units before rounding the endpoints."""
    parts = []
    for a, b in pairwise(points):
        length = math.dist(a, b)
        if not length:
            continue
        spans = _dash_spans(grid, length, values, straight=True)
        if spans is None:
            return None
        dx, dy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        for left, right in spans:
            if left == right == length:
                parts.append((b, b))
                continue
            p = a if left == 0 else (a[0] + dx * left, a[1] + dy * left)
            q = b if right == length else (a[0] + dx * right, a[1] + dy * right)
            parts.append((p, q))
    return parts


def _vertices(curve: Line | Polyline) -> tuple[XY, ...]:
    if isinstance(curve, Line):
        return curve.start, curve.end
    points = curve.points
    if curve.closed and points and points[-1] != points[0]:
        return (*points, points[0])
    return points


def hairline(
    grid: ViewerWindow,
    curve: Line | Polyline,
    fit: PreviewFit | None,
    dashes: tuple[float, ...] = (),
) -> tuple[str, bool] | None:
    """Render straight strokes with bounded work per segment."""
    points = _vertices(curve)
    pieces: Iterable[tuple[XY, XY]] = pairwise(points)
    if dashes:
        if isinstance(curve, Polyline) and len(dashes) != 2:
            return None
        if isinstance(curve, Polyline) and _dotted(grid, dashes):
            # Only the closed, short-sided convention is known. Longer
            # polylines keep a continuous pattern through the vertices.
            period = sum(map(abs, dashes))
            if (
                not curve.closed
                or len(points) - 1 > grid.remaining_dashes
                or any(math.dist(p, q) >= period for p, q in pairwise(points))
            ):
                return None
            grid.remaining_dashes -= max(0, len(points) - 1)
            pieces = ((p, p) for p in points[:-1])
        else:
            if (marks := _dashes(grid, points, dashes)) is None:
                return None
            pieces = marks
    eps = grid.pixel_tolerance

    def candidates(v: float) -> tuple[int, ...]:
        n = round(v)
        if abs(v - n) <= eps:
            return (n, n - 1) if v >= n - 1e-8 else (n - 1, n)
        return (math.floor(v),)

    parts = []
    fitted = False
    chosen: dict[XY, Pixel] = {}
    for p, q in pieces:
        if p == q and not dashes:
            continue
        x, y = grid.pixel_position(p)
        u, v = grid.pixel_position(q)
        if not all(abs(z) < 2**31 for z in (x, y, u, v)):
            return None
        a, b = candidates(x), candidates(y)
        c, d = candidates(u), candidates(v)
        start, end = (a[0], b[0]), (c[0], d[0])
        if p == q:
            parts.append(_strip(start, start))
            continue
        if max(len(a), len(b), len(c), len(d)) > 1:
            # Rounding an entire horizontal/vertical run to the wrong
            # side of a boundary can displace every pixel of the line.
            ambiguous = (
                len(a) == len(c) == 2 and abs(x - u) < 1e-7 and abs(y - v) >= 2
            ) or (len(b) == len(d) == 2 and abs(y - v) < 1e-7 and abs(x - u) >= 2)
            starts = [chosen[p]] if p in chosen else list(product(a, b))
            ends = [chosen[q]] if q in chosen else list(product(c, d))
            match = fit.segment(starts, ends) if fit else None
            if match:
                fitted |= ambiguous or match != (start, end)
                start, end = match
            elif ambiguous:
                return None
            else:
                start, end = starts[0], ends[0]
            chosen[p], chosen[q] = start, end
        if fit and fit.reverse_ties(start, end):
            fitted = True
            start, end = end, start
        parts.append(_strip(start, end))
    return ("".join(parts), fitted) if parts else None


class HatchPen:
    """Clip continuous hatch rows before rounding their endpoints.

    A long line snapped at the bounding box can miss the correct row by
    a whole pixel at a hole or a curved boundary. Work in coordinates
    parallel and normal to the hatch. Keep the SVG clip for every stroke.
    """

    def __init__(
        self,
        grid: ViewerWindow,
        loops: list[list[list[float]]],
        tangent_tol: float = 0.0,
    ):
        self.grid = grid
        self.loops = loops
        self.cost = sum(map(len, loops))
        self.tangent_tol = tangent_tol

    @classmethod
    def create(cls, grid: ViewerWindow, fill: Fill, line: HatchLine) -> HatchPen | None:
        if grid.pixel_scale == (1.0, 1.0) or not grid.remaining_hatch_strokes:
            return None
        if line.dashes:
            # Dash endpoints belong to the original lattice. Leave dot
            # families to the dedicated subpixel path.
            if any(abs(d) * grid.zoom < DOT_LIMIT for d in line.dashes[::2]):
                return None
            return cls(grid, [])
        loops = hatch_loops(fill, 512)
        if not loops:
            return None
        c, s = math.cos(line.angle), math.sin(line.angle)
        bx, by = line.base
        scale = max(abs(bx), abs(by))
        for loop in loops:
            for v in loop:
                scale = max(scale, abs(v[0]), abs(v[1]))
                x, y = v[0] - bx, v[1] - by
                v[0], v[1] = c * x + s * y, c * y - s * x
        # Account for rounding the vertices, subtracting the origin and
        # rotating into hatch space before the scanline test.
        return cls(grid, loops, 8 * math.ulp(scale))

    def intervals(
        self, level: float, start: float, end: float
    ) -> Iterator[tuple[float, float]]:
        cuts = sorted(
            u
            for loop in self.loops
            for u in _crossings(level, loop, tangent_tol=self.tangent_tol)
        )
        for a, b in zip(cuts[::2], cuts[1::2]):
            lo, hi = max(a, start), min(b, end)
            # The two roots at a tangent can differ slightly after a
            # rotation or a square root. Do not turn the sliver into a dot.
            if (hi - lo) * self.grid.zoom > 1e-5:
                yield lo, hi

    def segment(self, p: XY, q: XY) -> str:
        x, y = self.grid.pixel_position(p)
        u, v = self.grid.pixel_position(q)
        return _strip(
            (math.floor(x + 1e-8), math.floor(y + 1e-8)),
            (math.floor(u + 1e-8), math.floor(v + 1e-8)),
        )
