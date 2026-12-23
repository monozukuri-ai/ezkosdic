"""Geometric conversions for the CAD 2D IR 0.3 schema."""

from __future__ import annotations

import math
from collections.abc import Iterator
from itertools import pairwise
from typing import Any

from ._widths import normal, uniform_scale
from .drawing import (
    XY,
    Affine,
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


def _principal_axes(u: XY, v: XY) -> tuple[list[float], float, float, int]:
    # Diagonalize the 2x2 Gram matrix. The source axes need not be
    # perpendicular after a rotated symbol inside a nonuniform insertion.
    (a, b), (c, d) = u, v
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
    return major, min(ratio, 1.0), phase, sense


def _ellipse(e: Ellipse) -> dict[str, Any]:
    major, ratio, phase, sense = _principal_axes(e.axis_x, e.axis_y)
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
        "ratio": ratio,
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


def _crossings(
    y: float, loop: list[list[float]], *, tangent_tol: float = 0.0
) -> Iterator[float]:
    """Scanline intersections with half-open intervals at shared vertices."""
    previous = loop[-1]
    for vertex in loop:
        x0, y0 = previous[:2]
        x1, y1 = vertex[:2]
        bulge = previous[2] if len(previous) == 3 else 0.0
        previous = vertex
        if not bulge:
            if (y0 > y) != (y1 > y):
                yield (x1 - x0) * (y - y0) / (y1 - y0) + x0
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
                # Resolving a tangent in large world coordinates can produce
                # two spurious roots after projection. Only device pens opt
                # into coalescing roots within the input precision.
                if tangent_tol and abs(radius - abs(y - cy)) <= tangent_tol:
                    dx = 0.0
                else:
                    dx = math.sqrt(max(0.0, radius * radius - (y - cy) ** 2))
                yield cx + math.copysign(dx, (high - low) * bulge)


def _inside(point: list[float], loop: list[list[float]]) -> bool:
    x, y = point[:2]
    return sum(x < hit for hit in _crossings(y, loop)) % 2 == 1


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
            if (
                len(fill.loops) > 1
                and len(boundary) == 1
                and isinstance(boundary[0].geometry, Polyline)
                and boundary[0].geometry.closed
            ):
                # A -> B -> A has no interior, even as a hole. Preserve
                # the surrounding valid paths in the exported hatch.
                notes.add("Retraced fill edge with zero area omitted")
                continue
            raise UnsupportedGeometry("Degenerate fill boundary")
        loops.append(loop)
    if not loops:
        raise UnsupportedGeometry("Degenerate fill boundary")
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


def _width_insert(frame: Affine) -> dict[str, float]:
    # Widths are invariant under a rotation or reflection of the original
    # polyline. Factor the remaining stretch into an ordinary DXF INSERT.
    major, ratio, _, _ = _principal_axes(frame[:2], frame[2:4])
    scale = math.hypot(*major)
    return {
        "rotation": math.degrees(math.atan2(major[1], major[0])),
        "xscale": scale,
        "yscale": scale * ratio,
    }


def _wide_ellipse(e: Ellipse, frame: Affine, notes: set[str]) -> dict[str, Any]:
    fields = _ellipse(e)
    # Check that undoing the placement actually recovers a circle. An
    # ellipse already present in the source has no single bulge radius.
    a, b, c, d, _, _ = frame
    u, v = e.axis_x, e.axis_y
    det = a * d - b * c
    radius = uniform_scale(
        (
            d * u[0] - c * u[1],
            a * u[1] - b * u[0],
            d * v[0] - c * v[1],
            a * v[1] - b * v[0],
            0,
            0,
        )
    )
    if not radius or not det:
        notes.add("Elliptical polyline widths retained in source metadata only")
        return fields
    major = fields["major_axis"]
    scale = math.hypot(*major) * abs(det) / radius
    insert = {
        "rotation": math.degrees(math.atan2(major[1], major[0])),
        "xscale": scale,
        "yscale": scale * fields["ratio"],
    }
    if abs(e.sweep) == math.tau:
        # The IR normalizes a full ellipse to [0, 2π]. A taper also
        # needs its original seam and the direction across that seam.
        _, _, phase, sense = _principal_axes(u, v)
        insert["start"] = sense * (e.start_param - phase)
        insert["sweep"] = sense * e.sweep
    fields["metadata"] = {"kosdic": {"width_insert": insert}}
    notes.add("Elliptical polyline widths restored by a scaled block on DXF output")
    return fields


def wide_polyline(
    g: Geometry,
    widths: tuple[XY, ...],
    frame: Affine,
    notes: set[str],
) -> dict[str, Any]:
    """Preserve editable edges through the IR and DXF layout passes.

    IR 0.3 accepts a bulge per vertex. Store widths in metadata in the
    same units as the vertices, so a block applies its scale only once.
    """
    scale = uniform_scale(frame)
    closed = False
    projected = []
    metadata: dict[str, Any] = {}
    if isinstance(g, (Line, Polyline)):
        points = (g.start, g.end) if isinstance(g, Line) else g.points
        closed = isinstance(g, Polyline) and g.closed
        vertices = [list(p) for p in (points[:-1] if closed else points)]
        for (p, q), (start, end) in zip(pairwise(points), widths):
            factor = scale
            if factor is None:
                nx, ny = normal(p, q, frame)
                dx, dy = q[0] - p[0], q[1] - p[1]
                length = math.hypot(dx, dy)
                factor = abs(nx * dy - ny * dx) / length if length else 0.0
                if (
                    "width_insert" not in metadata
                    and max(start, end)
                    and abs(nx * dx + ny * dy) > 1e-10 * length * factor
                ):
                    metadata["width_insert"] = _width_insert(frame)
                    notes.add(
                        "Oblique polyline end faces projected in IR and restored on DXF output"
                    )
            projected.append([start * factor, end * factor])
    elif isinstance(g, Arc) and scale is not None:
        # Split long bulges at equal parameters, including at full turns.
        # The width varies linearly with the angle along the source arc.
        closed = abs(g.sweep) == math.tau
        count = max(1, math.ceil(abs(g.sweep) / math.pi))
        step = g.sweep / count
        start, end = widths[0]
        vertices = []
        for i in range(count + int(not closed)):
            angle = g.start_angle + step * i
            vertex = [
                g.center[0] + g.radius * math.cos(angle),
                g.center[1] + g.radius * math.sin(angle),
            ]
            if i < count:
                vertex.append(math.tan(step / 4))
                projected.append(
                    [
                        scale * ((1 - t) * start + t * end)
                        for t in (i / count, (i + 1) / count)
                    ]
                )
            vertices.append(vertex)
    elif isinstance(g, Ellipse):
        return _wide_ellipse(g, frame, notes)
    else:
        notes.add("Elliptical polyline widths retained in source metadata only")
        return geometry_fields(g, notes)
    if len(vertices) < 2 or (len(vertices) == 2 and vertices[0][:2] == vertices[1][:2]):
        raise UnsupportedGeometry("Degenerate wide polyline")
    metadata["segment_widths"] = projected
    return {
        "kind": "LWPOLYLINE",
        "vertices": vertices,
        "closed": closed,
        "metadata": {"kosdic": metadata},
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
