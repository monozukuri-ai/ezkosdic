"""Geometric conversions for the CAD 2D IR 0.3 schema."""

from __future__ import annotations

import math
from itertools import pairwise
from typing import Any

from .drawing import (
    XY,
    Arc,
    Bezier,
    Circle,
    Curve,
    Ellipse,
    Fill,
    Geometry,
    Line,
    Point,
    Polyline,
    Text,
)


class UnsupportedGeometry(ValueError):
    """An item cannot be represented without inventing source geometry."""


def _ellipse(e: Ellipse) -> dict[str, Any]:
    # Diagonalize the 2x2 Gram matrix. The source axes need not be
    # perpendicular after a rotated symbol inside a nonuniform insertion.
    (a, b), (c, d) = e.axis_x, e.axis_y
    phase = 0.5 * math.atan2(2 * (a * c + b * d), a * a + b * b - c * c - d * d)
    cs, sn = math.cos(phase), math.sin(phase)
    major = [a * cs + c * sn, b * cs + d * sn]
    minor = [-a * sn + c * cs, -b * sn + d * cs]
    norm = math.hypot(*major)
    if norm == 0:
        raise UnsupportedGeometry("Degenerate ellipse")
    ratio = math.hypot(*minor) / norm
    if not math.isfinite(ratio) or ratio <= 0:
        raise UnsupportedGeometry("Invalid ellipse ratio")
    sense = 1 if a * d - b * c > 0 else -1
    start = (sense * (e.start_param - phase)) % math.tau
    sweep = sense * e.sweep
    if abs(sweep) == math.tau:
        start, end, sweep = 0.0, math.tau, math.tau
    else:
        end = (start + sweep) % math.tau
    return {
        "kind": "ELLIPSE",
        "center": list(e.center),
        "major_axis": major,
        "ratio": min(ratio, 1.0),
        "start_param": start,
        "end_param": end,
        "ccw": sweep > 0,
    }


def _knots(curve: Bezier) -> list[float]:
    degree, count = curve.degree, len(curve.control_points)
    spans = count - degree
    return (
        [0.0] * (degree + 1)
        + [i / spans for i in range(1, spans)]
        + [1.0] * (degree + 1)
    )


def _sample_spline(curve: Bezier) -> list[XY]:
    # de Boor evaluation. More controls than degree+1 require assumed
    # knot spacing, reported explicitly by the caller.
    p = curve.degree
    controls = curve.control_points
    knots = _knots(curve)
    spans = len(controls) - p
    if spans > 8192 or spans * p * p > 8192 * 49:
        raise UnsupportedGeometry("Spline boundary exceeds the sampling budget")
    points = []
    for span in range(p, len(controls)):
        for step in range(12):
            t = ((span - p) + step / 12) / spans
            d = list(controls[span - p : span + 1])
            for r in range(1, p + 1):
                for j in range(p, r - 1, -1):
                    i = j + span - p
                    alpha = (t - knots[i]) / (knots[i + p - r + 1] - knots[i])
                    x, y = d[j - 1]
                    dx, dy = d[j][0] - x, d[j][1] - y
                    d[j] = (x + alpha * dx, y + alpha * dy)
            points.append(d[-1])
    return points


def _arc_vertices(
    center: XY, radius: float, start: float, sweep: float
) -> list[list[float]]:
    # Each vertex holds the bulge of the edge *leaving* it. Splitting at
    # quarter turns keeps a full circle representable and avoids tan(pi/2).
    count = max(2, math.ceil(abs(sweep) / (math.pi / 2)))
    delta = sweep / count
    return [
        [
            center[0] + radius * math.cos(start + i * delta),
            center[1] + radius * math.sin(start + i * delta),
            math.tan(delta / 4),
        ]
        for i in range(count)
    ]


def _boundary(curve: Curve, notes: set[str]) -> list[list[float]]:
    if isinstance(curve, Line):
        return [list(curve.start)] if curve.start != curve.end else []
    if isinstance(curve, Polyline):
        return [list(p) for p in curve.points[:-1]]
    if isinstance(curve, Arc):
        return _arc_vertices(curve.center, curve.radius, curve.start_angle, curve.sweep)
    if isinstance(curve, Circle):
        return _arc_vertices(curve.center, curve.radius, 0.0, math.tau)
    if isinstance(curve, Ellipse):
        notes.add("Elliptical fill boundary sampled")
        count = max(4, math.ceil(abs(curve.sweep) * 96 / math.tau))
        points = []
        for i in range(count):
            t = curve.start_param + curve.sweep * i / count
            points.append(
                [
                    z + math.cos(t) * x + math.sin(t) * y
                    for z, x, y in zip(curve.center, curve.axis_x, curve.axis_y)
                ]
            )
        return points
    if curve.degree == 1:
        return [list(p) for p in curve.control_points[:-1]]
    notes.add("Spline fill boundary sampled")
    if len(curve.control_points) > curve.degree + 1:
        notes.add("Uniform clamped knots assumed")
    return [list(p) for p in _sample_spline(curve)]


def _inside(point: list[float], loop: list[list[float]]) -> bool:
    x, y = point[:2]
    inside = False
    previous = loop[-1]
    for vertex in loop:
        x0, y0 = previous[:2]
        x1, y1 = vertex[:2]
        bulge = previous[2] if len(previous) == 3 else 0.0
        previous = vertex
        if not bulge:
            if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
                inside = not inside
            continue
        # Bulges emitted by _arc_vertices span at most a quarter turn.
        # Split at an interior y-extremum, then intersect each monotone
        # part with the ray to the right. Chords miss holes near the rim.
        k = (1 - bulge * bulge) / (4 * bulge)
        cx = (x0 + x1) / 2 - k * (y1 - y0)
        cy = (y0 + y1) / 2 + k * (x1 - x0)
        radius = math.hypot(x0 - cx, y0 - cy)
        levels = [y0, y1]
        if (x0 < cx < x1) or (x1 < cx < x0):
            levels.insert(1, cy + math.copysign(radius, (y0 - cy) + (y1 - cy)))
        for low, high in pairwise(levels):
            if (low > y) != (high > y):
                dx = math.sqrt(max(0.0, radius * radius - (y - cy) ** 2))
                if x < cx + math.copysign(dx, (high - low) * bulge):
                    inside = not inside
    return inside


def _fill(fill: Fill, notes: set[str]) -> dict[str, Any]:
    if not fill.solid and not fill.pattern_lines:
        raise UnsupportedGeometry(
            "Hatch pattern is external or lacks a valid repeat vector"
        )
    if not fill.closed:
        raise UnsupportedGeometry("Open fill boundary")
    loops = []
    total = 0
    for boundary in fill.loops:
        loop = []
        for segment in boundary:
            vertices = _boundary(segment.geometry, notes)
            total += len(vertices)
            if total > 200_000:
                raise UnsupportedGeometry("Fill vertex budget exceeded")
            loop.extend(vertices)
        if len(loop) < 3:
            raise UnsupportedGeometry("Degenerate fill boundary")
        loops.append(loop)
    if total * len(loops) > 5_000_000:
        raise UnsupportedGeometry("Fill nesting budget exceeded")
    paths = []
    for loop in loops:
        depth = sum(_inside(loop[0], other) for other in loops if other is not loop)
        paths.append({"vertices": loop, "is_outer": depth % 2 == 0})
    if fill.solid:
        return {"kind": "HATCH", "solid": True, "loops": paths}
    lines = [
        {
            "angle": math.degrees(line.angle) % 360,
            "base": list(line.base),
            "offset": list(line.offset),
            "dashes": list(line.dashes),
        }
        for line in fill.pattern_lines
    ]
    if len({(l.width, l.color) for l in fill.pattern_lines}) > 1:
        notes.add("Multiple hatch line appearances share a DXF entity style")
    return {
        "kind": "HATCH",
        "solid": False,
        "pattern": fill.pattern,
        "pattern_lines": lines,
        "loops": paths,
    }


def _text(text: Text, notes: set[str]) -> dict[str, Any]:
    if not text.text:
        raise UnsupportedGeometry("Empty text literal")
    parts = text.alignment.split()
    h = {"left": "left", "centre": "center", "center": "center", "right": "right"}
    v = {
        "baseline": "baseline",
        "middleline": "middle",
        "topline": "top",
        "bottomline": "bottom",
    }
    if len(parts) != 2 or parts[0] not in v or parts[1] not in h:
        notes.add("Unrecognized text alignment placed at baseline left")
        parts = ["baseline", "left"]
    if text.path != "right":
        notes.add("Text direction not represented by IR TEXT")
    if text.mirrored:
        notes.add("Reflection recorded in IR metadata and restored on DXF output")
    if text.mirror_direction and any(x not in (0, 1) for x in text.mirror_direction):
        notes.add("Unrecognized text mirror direction")
    if "\n" in text.text or "\r" in text.text:
        raise UnsupportedGeometry("Multiline text needs explicit paragraph layout")
    return {
        "kind": "TEXT",
        "text": text.text,
        "insert": list(text.insert),
        "height": text.height,
        "rotation": math.degrees(text.rotation),
        "width_factor": text.width_factor,
        "halign": h[parts[1]],
        "valign": v[parts[0]],
        "oblique_deg": math.degrees(text.slant),
    }


def geometry_fields(g: Geometry, notes: set[str]) -> dict[str, Any]:
    if isinstance(g, Line):
        if g.start == g.end:
            raise UnsupportedGeometry("Zero-length line")
        return {"kind": "LINE", "p1": list(g.start), "p2": list(g.end)}
    if isinstance(g, Polyline):
        points = g.points[:-1] if g.closed else g.points
        if len(points) < 2:
            raise UnsupportedGeometry("Degenerate polyline")
        return {
            "kind": "LWPOLYLINE",
            "vertices": [list(p) for p in points],
            "closed": g.closed,
        }
    if isinstance(g, Point):
        return {"kind": "POINT", "position": list(g.position)}
    if isinstance(g, Circle) or (isinstance(g, Arc) and abs(g.sweep) == math.tau):
        return {"kind": "CIRCLE", "center": list(g.center), "radius": g.radius}
    if isinstance(g, Arc):
        return {
            "kind": "ARC",
            "center": list(g.center),
            "radius": g.radius,
            "start_angle": math.degrees(g.start_angle) % 360,
            "end_angle": math.degrees(g.end_angle) % 360,
            "ccw": g.sweep > 0,
        }
    if isinstance(g, Ellipse):
        return _ellipse(g)
    if isinstance(g, Bezier):
        if g.degree > 7:
            raise UnsupportedGeometry("Spline degree exceeds IR profile")
        if g.degree == 1:
            return {
                "kind": "LWPOLYLINE",
                "vertices": [list(p) for p in g.control_points],
                "closed": g.control_points[0] == g.control_points[-1],
            }
        if len(g.control_points) != g.degree + 1:
            notes.add("Uniform clamped knots assumed")
        return {
            "kind": "SPLINE",
            "degree": g.degree,
            "control_points": [list(p) for p in g.control_points],
            "knots": _knots(g),
            "closed": False,
        }
    if isinstance(g, Text):
        return _text(g, notes)
    return _fill(g, notes)
