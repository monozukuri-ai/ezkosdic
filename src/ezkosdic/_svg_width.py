"""Geometric widths of straight and bulged KOSDIC polyline edges."""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import pairwise

from ._svg_common import _xy
from ._widths import IDENTITY, normal, uniform_scale, width_frame
from .drawing import (
    XY,
    Affine,
    Arc,
    Curve,
    Drawing,
    DrawingEntity,
    Ellipse,
    Line,
    Polyline,
)


def _edge(p: XY, q: XY, frame: Affine, widths: XY) -> str:
    nx, ny = normal(p, q, frame)
    if nx == ny == 0:
        return ""

    def offset(point: XY, size: float) -> str:
        return _xy((point[0] + nx * size / 2, point[1] + ny * size / 2))

    start, end = widths
    return (
        f"M{offset(p, start)}L{offset(q, end)}L{offset(q, -end)}L{offset(p, -start)}Z"
    )


def _bulge(g: Arc | Ellipse, widths: XY, scale: float) -> str:
    if isinstance(g, Arc):
        u, v, start = (g.radius, 0.0), (0.0, g.radius), g.start_angle
    else:
        u, v, start = g.axis_x, g.axis_y, g.start_param
    diameter = 2 * math.sqrt(abs(u[0] * v[1] - u[1] * v[0]))
    if not diameter:
        return ""
    # A linearly changing width traces two spirals. Use cubic Hermite
    # segments with exact endpoints and tangents, also after reflection.
    path = []
    for side in (1, -1):
        r0, r1 = (1 + side * w * scale / diameter for w in widths)
        # A pen wider than the diameter reaches the centre. Trim the
        # inner spiral at that angle before fitting the cubic segments.
        # Clamping the endpoints alone would change the entire taper.
        if max(r0, r1) <= 0:
            path.append("L" + _xy(g.center))
            break
        origin, sweep = start, g.sweep
        if r0 < 0:
            origin += sweep * (-r0 / (r1 - r0))
            sweep *= r1 / (r1 - r0)
            r0 = 0.0
        elif r1 < 0:
            sweep *= r0 / (r0 - r1)
            r1 = 0.0
        count = max(1, math.ceil(abs(sweep) / (math.pi / 16)))
        dr = r1 - r0
        control = ""
        for i in range(count + 1):
            t = i / count if side > 0 else 1 - i / count
            angle = origin + sweep * t
            c, s = math.cos(angle), math.sin(angle)
            r = r0 + t * dr
            x, y = u[0] * c + v[0] * s, u[1] * c + v[1] * s
            px, py = g.center[0] + r * x, g.center[1] + r * y
            dx = (dr * x + r * sweep * (v[0] * c - u[0] * s)) * side / (3 * count)
            dy = (dr * y + r * sweep * (v[1] * c - u[1] * s)) * side / (3 * count)
            if i == 0:
                path.append(("M" if side == 1 else "L") + _xy((px, py)))
            else:
                path.append(f"C{control} {_xy((px - dx, py - dy))} {_xy((px, py))}")
            control = _xy((px + dx, py + dy))
    return "".join(path) + "Z"


@dataclass(frozen=True)
class WidthPart:
    """An edge with an optional contour delimiting its visible ink."""

    curve: Curve
    width: float
    contour: str = ""
    transform: Affine | None = None


def width_parts(
    drawing: Drawing, item: DrawingEntity, g: Curve, *, dashed: bool
) -> Iterator[WidthPart]:
    """Keep simple pens intact, splitting only when the pen varies by edge."""
    widths = item.source.segment_widths
    frame = width_frame(drawing, item)
    a, b, c, d, _, _ = frame
    scale = math.sqrt(abs(a * d - b * c))
    first = widths[0][0]
    uniform = all(w == (first, first) for w in widths)
    similar = uniform_scale(frame) is not None
    if uniform and (not first or similar):
        yield WidthPart(g, first * scale)
        return
    if isinstance(g, (Line, Polyline)):
        points = (g.start, g.end) if isinstance(g, Line) else g.points
        if len(points) - 1 != len(widths):
            yield WidthPart(g, 0.0)
            return
        for (p, q), pair in zip(pairwise(points), widths):
            if max(pair) == 0:
                yield WidthPart(Line(p, q), 0.0)
                continue
            if dashed and not similar:
                # A sheared insertion also shears the dash end faces.
                # Keep the paper length along the edge and take the pen
                # direction from the original normal, including its scale.
                length = math.dist(p, q)
                if not length:
                    continue
                u, v = (q[0] - p[0]) / length, (q[1] - p[1]) / length
                nx, ny = normal(p, q, frame)
                local = Line((0, 0), (length, 0))
                contour = _edge(local.start, local.end, IDENTITY, pair)
                yield WidthPart(local, max(pair), contour, (u, v, nx, ny, *p))
            elif contour := _edge(p, q, frame, pair):
                yield WidthPart(Line(p, q), max(pair) * scale, contour)
        return
    transform = None
    if isinstance(g, (Arc, Ellipse)):
        if dashed and isinstance(g, Ellipse):
            # Express the source circle in an area-preserving frame. This
            # keeps the dash ends radial and the projected taper exact.
            x, y = g.axis_x, g.axis_y
            r = math.sqrt(abs(x[0] * y[1] - x[1] * y[0]))
            if r:
                transform = (x[0] / r, x[1] / r, y[0] / r, y[1] / r, *g.center)
                g = Arc((0, 0), r, g.start_param, g.sweep)
        if contour := _bulge(g, widths[0], scale):
            yield WidthPart(g, max(widths[0]) * scale, contour, transform)
            return
    yield WidthPart(g, first * scale)
