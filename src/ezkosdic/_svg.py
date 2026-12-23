"""Render a sheet in its own coordinates with exact viewport masks."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import groupby, pairwise
from typing import TYPE_CHECKING
from xml.etree.ElementTree import Element, SubElement, tostring

from ._fonts import ViewerFont
from ._ir_geometry import _ellipse, _sample_spline
from ._outline import OutlineFont
from ._preview import preview_box, preview_triangles, r15_source
from ._preview_pen import (
    HatchPen,
    circular_pen,
    dashed_curve,
    ellipse_pen,
    end_dash,
    hairline,
    narrow_band,
    round_mark,
    strips,
)
from ._shx import ShxFonts
from ._svg_common import _n, _safe, _xy
from ._svg_text import Lettering, draw_text
from ._svg_viewer import (
    DOT_LIMIT,
    ViewerVisibility,
    ViewerWindow,
    dot_clip,
    hatch_bounds,
)
from ._svg_width import width_parts
from .drawing import (
    XY,
    Arc,
    Bezier,
    Circle,
    Curve,
    Drawing,
    DrawingEntity,
    Ellipse,
    Fill,
    HatchLine,
    Line,
    Point,
    Polyline,
    Segment,
    Text,
)

if TYPE_CHECKING:
    from ._preview_fit import PreviewFit

_MM = {"mm": 1.0, "cm": 10.0, "m": 1e3, "km": 1e6, "um": 1e-3}


def _path(curve: Curve, move: bool = True) -> str:
    if isinstance(curve, (Line, Polyline)):
        pts = (curve.start, curve.end) if isinstance(curve, Line) else curve.points
        return ("M" + _xy(pts[0]) if move else "") + "".join(
            "L" + _xy(p) for p in pts[1:]
        )
    if isinstance(curve, Bezier):
        ctrl = curve.control_points
        head = "M" + _xy(ctrl[0]) if move else ""
        if len(ctrl) == curve.degree + 1 and curve.degree in (2, 3):
            return (
                head
                + ("Q" if curve.degree == 2 else "C")
                + " ".join(map(_xy, ctrl[1:]))
            )
        points = list(ctrl) if curve.degree == 1 else [*_sample_spline(curve), ctrl[-1]]
        return head + "".join("L" + _xy(p) for p in points[1:])
    if isinstance(curve, Ellipse):
        tr = _ellipse(curve)
        ux, uy = tr["major_axis"]
        rx = math.hypot(ux, uy)
        ry = rx * tr["ratio"]
        rotation = math.degrees(math.atan2(uy, ux))
        x, y = curve.axis_x, curve.axis_y
        start = curve.start_param
        sweep = curve.sweep
        forward = int(sweep * (x[0] * y[1] - x[1] * y[0]) > 0)
    else:
        rx = ry = curve.radius
        x, y = (rx, 0.0), (0.0, ry)
        rotation = 0.0
        start = curve.start_angle if isinstance(curve, Arc) else 0.0
        sweep = curve.sweep if isinstance(curve, Arc) else math.tau
        forward = int(sweep > 0)
    cx, cy = curve.center

    def at(t: float) -> str:
        return _xy(
            (
                cx + x[0] * math.cos(t) + y[0] * math.sin(t),
                cy + x[1] * math.cos(t) + y[1] * math.sin(t),
            )
        )

    parts = ["M" + at(start)] if move else []
    # SVG uses endpoint arcs. At nearly coincident endpoints a float32
    # renderer can choose the wrong centre, turning a tiny cut into a loop.
    # The chord error here is at most 1.25e-15 times the larger radius.
    if abs(sweep) <= 1e-7:
        return "".join(parts) + "L" + at(start + sweep)
    count = 2 if abs(sweep) >= math.tau - 1e-7 else 1
    for i in range(1, count + 1):
        large = int(abs(sweep) / count > math.pi)
        parts.append(
            f"A{_n(rx)} {_n(ry)} {_n(rotation)} {large} {forward} {at(start + i * sweep / count)}"
        )
    return "".join(parts)


def _loop(segments: tuple[Segment, ...]) -> str:
    return "".join(_path(s.geometry, i == 0) for i, s in enumerate(segments)) + "Z"


def _paired_dot(drawing: Drawing, index: int, arc: Arc, width: float) -> bool:
    """Two adjacent semicircles with a diameter-wide pen form a solid mark."""
    if not math.isclose(abs(arc.sweep), math.pi) or not math.isclose(
        width, 2 * arc.radius, rel_tol=1e-6
    ):
        return False
    here = drawing.entities[index]
    src = here.source
    angle = arc.start_angle + arc.sweep / 2
    for j in (index - 1, index + 1):
        if not 0 <= j < len(drawing.entities):
            continue
        other = drawing.entities[j]
        curve, link = other.geometry, other.source
        if (
            isinstance(curve, Arc)
            and not link.blanked
            and link.view_index == src.view_index
            and link.placement_path == src.placement_path
            and link.layer == src.layer
            and link.segment_widths == src.segment_widths
            and other.style.color == here.style.color
            and not other.style.dashes
            and math.isclose(curve.radius, arc.radius)
            and math.dist(curve.center, arc.center) <= 1e-6 * arc.radius
            and math.isclose(abs(curve.sweep), math.pi)
            and math.isclose(math.cos(angle - curve.start_angle - curve.sweep / 2), -1)
        ):
            return True
    return False


def _dashes(
    values: tuple[float, ...], width: float, *, geometric: bool = False
) -> dict[str, str]:
    if len(values) < 2:
        return {}
    attrs = {"stroke-dasharray": " ".join(_n(abs(v) or width) for v in values)}
    # A dot can be a tiny positive length. With a geometric pen compare
    # with the gap as well, as in outline::spans. A sheet hairline keeps
    # round ends on subpixel marks so they survive rasterisation.
    if any(
        0 < on < width * 0.05 and (not geometric or on < -off * 0.05)
        for on, off in zip(values[::2], values[1::2])
    ):
        attrs["stroke-linecap"] = "round"
    return attrs


def _centered_dashes(length: float, dash: float, gap: float) -> dict[str, str]:
    """Start and end an open segment with equally long visible strokes."""
    period = dash + gap
    if length < period:
        return {}
    first = end_dash(length, dash, gap)
    if first > dash:
        return {"stroke-dasharray": f"{_n(first)} {_n(gap)}"}
    return {
        "stroke-dasharray": f"{_n(dash)} {_n(gap)}",
        "stroke-dashoffset": _n(dash - first),
    }


def _dotted_line(g: Line, dash: float, gap: float) -> str | None:
    """Center the inner dots on a long segment, leaving room for its endpoints."""
    period = dash + gap
    length = math.dist(g.start, g.end)
    if length < 2 * period:
        return None

    def at(distance: float) -> str:
        t = distance / length
        x, y = g.start
        return _xy((x + (g.end[0] - x) * t, y + (g.end[1] - y) * t))

    first = period + (length % period - dash) / 2
    # Stop halfway through the gap after the final inner dot.
    return f"M{at(first)}L{at(length - first + gap / 2)}"


def _preview_dots(g: Arc | Polyline, period: float) -> dict[str, str]:
    """KOSCAD centres a run of dots, drawing a short curve continuously."""
    if isinstance(g, Arc):
        length = abs(g.sweep) * g.radius
    else:
        length = sum(math.dist(p, q) for p, q in pairwise(g.points))
    if length < period:
        return {}
    return {
        "stroke-dasharray": f"0 {_n(period)}",
        "stroke-dashoffset": _n(-(length % period) / 2),
        "stroke-linecap": "round",
    }


def _preview_chain(
    g: Line, dashes: tuple[float, ...], attrs: dict[str, str]
) -> dict[str, str]:
    """Fit the long end strokes of a chain line around its shorter dashes."""
    period = sum(map(abs, dashes))
    length = math.dist(g.start, g.end)
    if length < period:
        return {}
    dash = dashes[0]
    remainder = length % period
    if remainder <= dash:
        attrs["stroke-dashoffset"] = _n((dash - remainder) / 2)
    elif length / period <= 64:
        # The end dash is longer than the nominal one. A dash offset alone
        # would introduce unwanted gaps at both ends of the segment.
        end = _n((dash + remainder) / 2)
        pattern = attrs["stroke-dasharray"].split()
        middle = pattern[1:] + pattern * (math.floor(length / period) - 1)
        attrs["stroke-dasharray"] = " ".join((end, *middle, end, "0"))
    return attrs


def _symbol_scales(drawing: Drawing) -> list[float]:
    """Accumulate symbol scales independently of sheet and camera zoom."""
    scales: list[float] = []
    for p in drawing.placements:
        a, b, c, d, _, _ = p.local
        parent = p.source.parent_placement
        # Use the area-equivalent scale for nonuniform and reflected insertions.
        factor = math.sqrt(abs(a * d - b * c))
        if parent is not None:
            factor *= scales[parent]
        scales.append(factor if factor > 0 and math.isfinite(factor) else 1.0)
    return scales


@dataclass(frozen=True)
class _Canvas:
    drawing: Drawing
    defs: Element
    base_width: float
    lettering: Lettering
    grid: ViewerWindow | None
    screen: bool
    triangles: dict[int, tuple[XY, ...]]
    fit: PreviewFit | None

    def _pixel_arc(self, attrs: dict[str, str]) -> None:
        if self.grid and self.grid.pixel_scale != (1.0, 1.0):
            attrs["shape-rendering"] = "crispEdges"
            attrs["transform"] = self.grid.pixel_transform()

    def _color(self, name: str | None) -> str:
        if self.grid and name and name.lower() == "green":
            return "#00ff00"
        if name and re.fullmatch(
            r"#[0-9a-fA-F]{6}|black|red|yellow|green|cyan|blue|magenta",
            name,
            re.IGNORECASE,
        ):
            return name.lower()
        # KOSDIC white is the adaptive foreground on a white drawing sheet.
        return "white" if self.screen else ("black" if self.grid else "#111111")

    def _pattern(self, line: HatchLine, name: str, width: float) -> None:
        c, s = math.cos(line.angle), math.sin(line.angle)
        dx, dy = line.offset
        x, y = line.base
        pitch = abs(c * dy - s * dx)
        if pitch == 0:
            return
        # Keep both pattern axes in drawing units so round dot caps keep their size.
        matrix = (c, s, dx / pitch, dy / pitch, x - dx / 2, y - dy / 2)
        period = sum(abs(v) or width for v in line.dashes) or pitch
        pattern = SubElement(
            self.defs,
            "pattern",
            id=name,
            patternUnits="userSpaceOnUse",
            patternTransform="matrix(" + " ".join(map(_n, matrix)) + ")",
            width=_n(period),
            height=_n(pitch),
        )
        SubElement(
            pattern,
            "path",
            {
                "stroke-width": _n(width if self.screen else line.width or width),
                **_dashes(line.dashes, width),
            },
            d=f"M0 {_n(pitch / 2)}H{_n(period)}",
            stroke=self._color(line.color),
        )

    def _fill(
        self,
        group: Element,
        g: Fill,
        attrs: dict[str, str],
        index: int,
        color: str,
        width: float,
    ) -> None:
        if not g.closed or (not g.solid and not g.pattern_lines):
            for loop in g.loops:
                for part in loop:
                    SubElement(
                        group,
                        "path",
                        attrs,
                        d=_path(part.geometry),
                        stroke=color,
                        fill="none",
                        **{"stroke-width": _n(width)},
                    )
            return
        if self.grid and (disk := round_mark(self.grid, g)):
            path = disk
            attrs["shape-rendering"] = "crispEdges"
            attrs["transform"] = self.grid.paper_transform()
        elif triangle := self.triangles.get(index):
            path = "M" + "L".join(map(_xy, triangle)) + "Z"
            attrs["data-preview-repair"] = "retraced-triangle"
            attrs["shape-rendering"] = "crispEdges"
        elif self.fit and self.grid and (rim := self.fit.polygon_rim(g)):
            rings, clear = rim
            outline = {
                **attrs,
                "shape-rendering": "crispEdges",
                "transform": self.grid.paper_transform(),
            }
            if clear:
                path = "".join(
                    "M" + "L".join(f"{x + 0.5} {y + 0.5}" for x, y in ring[:-1]) + "Z"
                    for ring in rings
                )
            else:
                path = "".join(_loop(loop) for loop in g.loops)
            # Use even-odd for the interior, nonzero for overlapping
            # strips at the vertices. The view clips both paths.
            interior = {**(outline if clear else attrs), "fill-rule": "evenodd"}
            SubElement(group, "path", interior, d=path, fill=color)
            outline["data-preview-fit"] = "rim"
            SubElement(
                group, "path", outline, d="".join(map(strips, rings)), fill=color
            )
            return
        elif (
            self.fit
            and g.solid
            and len(g.loops) == 1
            and len(g.loops[0]) == 1
            and isinstance(curve := g.loops[0][0].geometry, (Circle, Arc))
            and (chords := self.fit.chords(curve))
        ):
            path = _path(chords) + "Z"
            attrs["data-preview-fit"] = "chords"
            self._pixel_arc(attrs)
        else:
            path = "".join(_loop(loop) for loop in g.loops)
        attrs["fill-rule"] = "evenodd"
        if g.solid:
            SubElement(group, "path", attrs, d=path, fill=color)
        bounds = hatch_bounds(g) if self.grid and g.pattern_lines else None
        contains = (
            dot_clip(g, self.grid.zoom)
            if self.grid and self.grid.thumbnail and bounds
            else None
        )
        mask = None
        phases = self.fit.hatch_phases(g, bounds) if self.fit else {}
        for j, line in enumerate(g.pattern_lines):
            fitted = phases.get(line.id, line)
            corner = self.fit.dot_corner if self.fit and fitted is not line else None
            pen = HatchPen.create(self.grid, g, fitted) if self.grid else None
            if (
                self.grid
                and (
                    strokes := self.grid.hatch(
                        fitted, bounds, contains, corner, pen=pen
                    )
                )
                is not None
            ):
                if not strokes:
                    continue
                if mask is None:
                    mask = f"hatch{index}"
                    parent = SubElement(self.defs, "clipPath", id=mask)
                    SubElement(parent, "path", {"clip-rule": "evenodd"}, d=path)
                marks = attrs.copy()
                if fitted is not line:
                    marks["data-preview-fit"] = "phase"
                if pen:
                    # The clip stays in paper coordinates. Only the pen
                    # outlines use integer device coordinates. Adjacent
                    # strips must accumulate even at a shared vertex.
                    parent = SubElement(group, "g", {"clip-path": f"url(#{mask})"})
                    marks.pop("fill-rule")
                    marks["shape-rendering"] = "crispEdges"
                    marks["transform"] = self.grid.paper_transform()
                    SubElement(
                        parent, "path", marks, d=strokes, fill=self._color(line.color)
                    )
                    continue
                if (
                    self.grid.thumbnail
                    and line.dashes
                    and all(
                        abs(v) * self.grid.zoom < DOT_LIMIT for v in line.dashes[::2]
                    )
                ):
                    marks["shape-rendering"] = "crispEdges"
                SubElement(
                    group,
                    "path",
                    marks,
                    d=strokes,
                    fill="none",
                    stroke=self._color(line.color),
                    **{
                        "clip-path": f"url(#{mask})",
                        "stroke-width": _n(1 / self.grid.zoom),
                    },
                )
                continue
            name = f"pat{index}-{j}"
            self._pattern(line, name, width)
            SubElement(group, "path", attrs, d=path, fill=f"url(#{name})")

    def draw(
        self, group: Element, item: DrawingEntity, index: int, symbol_scale: float
    ) -> None:
        s = item.style
        g = item.geometry
        screen = self.screen
        color = self._color(s.color)
        width = self.base_width
        if not screen and s.line_width is not None and s.line_width > 0:
            width = s.line_width
            if "LINE_THICKNESS" not in s.by_layer:
                width *= symbol_scale
        attrs = {
            "data-entity": str(item.entity_id),
            "data-layer": _safe(item.source.layer),
        }
        if item.source.callout_id is not None:
            attrs.update(
                {
                    "data-callout": str(item.source.callout_id),
                    "data-role": item.source.role or "",
                }
            )
        if isinstance(g, Text):
            draw_text(SubElement(group, "g", attrs), g, color, self.lettering)
        elif isinstance(g, Point):
            SubElement(
                group,
                "circle",
                attrs,
                cx=_n(g.position[0]),
                cy=_n(g.position[1]),
                r=_n(width / 2),
                fill=color,
            )
        elif isinstance(g, Fill):
            self._fill(group, g, attrs, index, color, width)
        else:
            dashes = s.dashes
            if (
                self.grid
                and not screen
                and sum(map(abs, dashes)) * self.grid.zoom < 0.25
            ):
                # A repeat far below one thumbnail pixel can disappear or
                # alias to arbitrary gaps in different browser rasterizers.
                dashes = ()
            blanked = item.source.blanked
            if any(pair != (0, 0) for pair in item.source.segment_widths):
                parts = width_parts(self.drawing, item, g, dashed=bool(dashes))
                for j, part in enumerate(parts):
                    detail = attrs.copy()
                    if part.contour:
                        if not dashes:
                            SubElement(
                                group, "path", detail, d=part.contour, fill=color
                            )
                            continue
                        # Stroke the widest pen through the exact contour.
                        # Path count stays independent of the dash count.
                        name = f"width{index}-{j}"
                        mask = SubElement(
                            self.defs,
                            "clipPath",
                            id=name,
                            clipPathUnits="userSpaceOnUse",
                        )
                        SubElement(mask, "path", d=part.contour)
                        detail["clip-path"] = f"url(#{name})"
                        if part.transform:
                            detail["transform"] = (
                                "matrix(" + " ".join(map(_n, part.transform)) + ")"
                            )
                    pen = part.width or self.base_width
                    if not part.width and not dashes:
                        detail["vector-effect"] = "non-scaling-stroke"
                        pen = 1.0
                    elif screen:
                        pen = max(pen, self.base_width)
                    elif (
                        self.grid
                        and self.grid.thumbnail
                        and not s.dashes
                        and not blanked
                        and isinstance(g, Arc)
                        and not part.contour
                        and g.radius * self.grid.zoom < 1.5
                        and _paired_dot(self.drawing, index, g, pen)
                    ):
                        # With butt caps both halves can fade at the seam.
                        # Keep the analytic arcs and the two source IDs.
                        detail["stroke-linecap"] = "round"
                        pen = max(pen, 1 / self.grid.zoom)
                    elif (
                        self.grid
                        and not s.dashes
                        and not blanked
                        and (band := narrow_band(self.grid, part.curve, pen))
                    ):
                        detail["shape-rendering"] = "crispEdges"
                        detail["transform"] = self.grid.paper_transform()
                        SubElement(group, "path", detail, d=band, fill=color)
                        continue
                    self._stroke(
                        group,
                        part.curve,
                        detail,
                        color,
                        pen,
                        dashes,
                        blanked,
                        geometric=bool(part.width),
                    )
                return
            # A zero line weight denotes a hairline. Non-scaling stroke would
            # also change dash lengths from drawing units to screen pixels.
            # Converter styles also use tiny positive weights for hairlines.
            # Geometric polyline widths were handled separately above.
            if not screen and (
                (s.line_width or 0) <= 0
                or (
                    self.grid
                    and self.grid.pixel_scale != (1.0, 1.0)
                    and not s.dashes
                    and not blanked
                    and width * self.grid.zoom < DOT_LIMIT
                )
            ):
                if not blanked:
                    path = self._hairline(group, g, attrs, color, dashes)
                    if path is None:
                        return
                    g = path
                if not dashes:
                    width = 1.0
                    attrs["vector-effect"] = "non-scaling-stroke"
            self._stroke(group, g, attrs, color, width, dashes, blanked)

    def _hairline(
        self,
        group: Element,
        g: Curve,
        attrs: dict[str, str],
        color: str,
        dashes: tuple[float, ...],
    ) -> Curve | None:
        """Return the centreline for ordinary stroking, or emit a device pen."""
        grid = self.grid
        path = None
        if dashes and isinstance(g, (Circle, Arc)):
            if not grid or grid.pixel_scale == (1.0, 1.0):
                return g
            result = dashed_curve(grid, g, dashes, self.fit)
            if not result:
                return g
            path, fitted = result
            if fitted:
                attrs["data-preview-fit"] = "subdivision"
        elif dashes and not isinstance(g, (Line, Polyline)):
            return g
        elif grid and isinstance(g, Circle):
            path = round_mark(grid, g)
        if not path and self.fit and isinstance(g, (Circle, Arc, Ellipse)):
            # Prefer a close match on the device grid before considering
            # a coarser polygon that departs visibly from the circle.
            if points := self.fit.fine_curve(g):
                attrs["data-preview-fit"] = "subdivision"
                path = strips(points)
            elif not isinstance(g, Ellipse) and (chords := self.fit.chords(g)):
                attrs["data-preview-fit"] = "chords"
                self._pixel_arc(attrs)
                g = chords
        if grid and grid.pixel_scale != (1.0, 1.0):
            if not path and grid.r15_curves:
                if isinstance(g, (Circle, Arc)):
                    path = circular_pen(grid, g)
                elif isinstance(g, Ellipse):
                    path = ellipse_pen(grid, g)
            if isinstance(g, (Line, Polyline)) and (
                pen := hairline(grid, g, self.fit, dashes)
            ):
                path, fitted = pen
                if fitted:
                    attrs.setdefault("data-preview-fit", "rounding")
            if path:
                attrs["shape-rendering"] = "crispEdges"
                attrs["transform"] = grid.paper_transform()
                SubElement(group, "path", attrs, d=path, fill=color)
                return None
            if isinstance(g, (Arc, Ellipse, Bezier)) or (
                isinstance(g, Circle) and g.radius * grid.zoom >= 1
            ):
                self._pixel_arc(attrs)
        return g

    def _stroke(
        self,
        group: Element,
        g: Curve,
        attrs: dict[str, str],
        color: str,
        width: float,
        dashes: tuple[float, ...],
        blanked: bool,
        *,
        geometric: bool = False,
    ) -> None:
        screen = self.screen
        window = self.grid if screen else None
        close = isinstance(g, Polyline) and g.closed
        if (
            isinstance(g, (Line, Polyline))
            and not blanked
            and len(dashes) == 2
            and dashes[0] >= -dashes[1] > 0
        ):
            # Reset simple dash patterns at each vertex, before viewport clipping.
            points = (g.start, g.end) if isinstance(g, Line) else g.points
            if close and points[-1] != points[0]:
                points = (*points, points[0])
            for p, q in pairwise(points):
                SubElement(
                    group,
                    "path",
                    attrs,
                    d=f"M{_xy(p)}L{_xy(q)}",
                    stroke=color,
                    fill="none",
                    **{"stroke-width": _n(width)},
                    **_centered_dashes(math.dist(p, q), dashes[0], -dashes[1]),
                )
            return
        if window is not None and not dashes and width == self.base_width:
            if isinstance(g, Line):
                g = Line(window.snap(g.start), window.snap(g.end))
            elif isinstance(g, Polyline):
                g = Polyline(tuple(map(window.snap, g.points)), g.closed)
        path = _path(g) + ("Z" if close else "")
        dash_attrs = _dashes(dashes, width, geometric=geometric)
        if self.grid and self.grid.thumbnail:
            if (
                isinstance(g, (Circle, Arc))
                and len(dashes) == 2
                and dashes[0] > 0 > dashes[1]
                and not blanked
                and not geometric
                and (isinstance(g, Circle) or abs(g.sweep) == math.tau)
            ):
                # A closed run repeats a whole number of times, with one
                # gap at the seam. Preserve the original dash/gap ratio.
                repeats = math.tau * g.radius / (dashes[0] - dashes[1])
                if math.isfinite(repeats):
                    count = math.floor(repeats + 0.5)
                    if count:
                        factor = repeats / count
                        dash_attrs["stroke-dasharray"] = " ".join(
                            _n(abs(d) * factor) for d in dashes
                        )
                    else:
                        dash_attrs = {}
            elif (
                isinstance(g, Arc)
                and len(dashes) == 2
                and dashes[0] >= -dashes[1] > 0
                and not blanked
                and not geometric
            ):
                dash_attrs = _centered_dashes(
                    abs(g.sweep) * g.radius, dashes[0], -dashes[1]
                )
            elif (
                isinstance(g, (Arc, Polyline))
                and len(dashes) == 2
                and dashes[1] < 0
                and "stroke-linecap" in dash_attrs
            ):
                period = sum(map(abs, dashes))
                if (
                    isinstance(g, Polyline)
                    and g.closed
                    and not blanked
                    and all(math.dist(p, q) < period for p, q in pairwise(g.points))
                ):
                    # A short closed dotted polygon marks each corner.
                    # A continuous dash run can skip entire sides.
                    points = g.points
                    if points[0] == points[-1]:
                        points = points[:-1]
                    path = "".join(f"M{_xy(self.grid.snap(p))}h0" for p in points)
                    width = max(width, 1 / self.grid.zoom)
                    dash_attrs = {"stroke-linecap": "round"}
                else:
                    dash_attrs = _preview_dots(g, period)
            elif (
                isinstance(g, Line)
                and len(dashes) in (4, 6)
                and dashes[0] > 0
                and all(d < 0 for d in dashes[1::2])
            ):
                dash_attrs = _preview_chain(g, dashes, dash_attrs)
        if (
            isinstance(g, Line)
            and len(dashes) == 2
            and dashes[1] < 0
            and "stroke-linecap" in dash_attrs
        ):
            inner = _dotted_line(g, dashes[0], -dashes[1])
            if inner:
                SubElement(
                    group,
                    "path",
                    attrs,
                    d=f"M{_xy(g.start)}h0M{_xy(g.end)}h0",
                    stroke=color,
                    fill="none",
                    **{"stroke-width": _n(width), "stroke-linecap": "round"},
                )
                path = inner
        SubElement(
            group,
            "path",
            attrs,
            d=path,
            stroke=color,
            fill=("black" if screen else "white") if blanked else "none",
            **{"stroke-width": _n(width)},
            **dash_attrs,
        )


def _screen_hairlines(
    defs: Element, paper: Element, w: float, h: float, view_box: str
) -> None:
    """Keep fine solid strokes legible at thumbnail sizes without changing print weights."""
    widths = {
        p.attrib["stroke-width"]
        for p in paper.iter("path")
        if "stroke-width" in p.attrib
        and "stroke-dasharray" not in p.attrib
        and "vector-effect" not in p.attrib
    }
    rules = []
    for width in sorted(widths):
        # Screen strokes below 1/8 CSS pixel can rasterize to pure white.
        if float(width) <= 0:
            continue
        x, y = w / (8 * float(width)), h / (8 * float(width))
        if not math.isfinite(x + y):
            continue
        rules.append(
            f"@media screen and (max-width:{_n(x)}px),screen and (max-height:{_n(y)}px){{"
            f'svg[viewBox="{view_box}"] path[data-entity][stroke-width="{width}"]'
            ":not([stroke-dasharray]):not([vector-effect]){vector-effect:non-scaling-stroke;stroke-width:1px}}"
        )
    if rules:
        SubElement(defs, "style").text = "\n".join(rules)


def _line_sheet_scale(drawing: Drawing, w: float, h: float) -> float:
    # Some symbols have no transverse extent except for floating point
    # roundoff. Both the SVG viewport and a coincident clip polygon can
    # collapse to zero pixels. Only a fully contained hairline sheet can
    # safely omit this otherwise redundant mask.
    short, long = sorted((w, h))
    if (
        not drawing.entities
        or short >= 1
        or short > long * 1e-12
        or not math.isfinite(long / short)
    ):
        return 1.0
    corners = ((0.0, 0.0), (w, 0.0), (w, h), (0.0, h))
    if any(
        v.boundary or (v.window_clip and v.window != corners) for v in drawing.views
    ):
        return 1.0
    for e in drawing.entities:
        g = e.geometry
        if not isinstance(g, Line) or e.style.line_width or e.style.dashes:
            return 1.0
        if not all(0 <= x <= w and 0 <= y <= h for x, y in (g.start, g.end)):
            return 1.0
    factor = 1 / short
    return factor if math.isfinite(factor) and math.isfinite(factor * long) else 1.0


def render(
    drawing: Drawing,
    *,
    clip: bool = True,
    font_map: Mapping[str, str] | None = None,
    shx_fonts: ShxFonts = (),
    viewer_text: bool = False,
    viewer_size: tuple[int, int] | None = None,
    viewer_font: ViewerFont | None = None,
    preview_window: bool = False,
    preview_png: bytes | None = None,
) -> str:
    if len(drawing.sheets) != 1 or drawing.space != "paper":
        raise ValueError("Select one sheet for SVG output")
    sheet = drawing.sheets[0]
    w, h = sheet.size or (0.0, 0.0)
    if min(w, h) <= 0:
        if not preview_window:
            raise ValueError("SVG requires a positive sheet size")
        # A line symbol may have zero paper height. KOSCAD also writes
        # -1e20 for missing extents. Use the origin for the y flip in
        # both cases to avoid cancelling the independent !DP coordinates.
        w = h = 0.0
    unit_scale = 1.0 if preview_window else _line_sheet_scale(drawing, w, h)
    scale = _MM.get(sheet.unit or "")
    suffix = "mm" if scale else ""
    screen = viewer_size is not None
    if screen and preview_window:
        raise ValueError("Choose either viewer_size or preview_window")
    if viewer_font is not None and not screen:
        raise ValueError("viewer_font requires viewer_size")
    grid = None
    preview_pixel = None
    offset = {}
    vw, vh = w, h
    if viewer_size is not None:
        grid = ViewerWindow.fit(viewer_size, w, h)
        width, height = map(str, viewer_size)
        view_box = f"0 0 {width} {height}"
        transform = grid.transform()
        base_width = 1 / grid.zoom
    else:
        transform = f"translate(0 {_n(h)}) scale(1 -1)"
        if preview_window:
            left, top, vw, vh = preview_box(drawing, h)
            view_box = " ".join(map(_n, (left, top, vw, vh)))
            offset = {"x": _n(left), "y": _n(top)}
        else:
            view_box = f"0 0 {_n(w * unit_scale)} {_n(h * unit_scale)}"
            if unit_scale != 1:
                transform = f"scale({_n(unit_scale)}) " + transform
        if preview_window and drawing.info.preview_size:
            cols, rows = drawing.info.preview_size
            width, height = str(cols), str(rows)
            converters = {
                f.value
                for f in drawing.info.metadata
                if f.record == "!DA" and f.key == "변환소프트웨어명"
            }
            centres = drawing.info.version == "1.1" and converters in (
                {"KOSDIC변환기"},
                {"KOSCAD"},
            )
            grid = ViewerWindow.preview(
                (cols, rows), left, h - top, vw, vh, centres=centres, sheetless=h == 0
            )
            grid.r15_curves = (
                centres and converters == {"KOSDIC변환기"} and r15_source(drawing.info)
            )
            preview_pixel = 1 / grid.zoom
        else:
            if preview_window:
                # Keep the cell layout in physical units when the
                # thumbnail was not decoded, without assuming a DPI.
                preview_pixel = 0.0
            width = _n(vw * (scale or 1)) + suffix
            height = _n(vh * (scale or 1)) + suffix
        base_width = preview_pixel or (math.hypot(w, h) or math.hypot(vw, vh)) * 0.0015
    root = Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width=width,
        height=height,
        viewBox=view_box,
        overflow="hidden",
    )
    SubElement(root, "title").text = _safe(
        sheet.name or sheet.number or f"Sheet {sheet.id}"
    )
    defs = SubElement(root, "defs")
    # Preserve the physical size for print while making sub-pixel symbols
    # visible when the SVG is opened in its own browser window.
    if not screen and not preview_window and scale and min(w, h) * scale < 25.4 / 96:
        SubElement(
            defs, "style"
        ).text = "@media screen{svg:root{width:100%;height:100%}}"
    SubElement(
        root,
        "rect",
        offset,
        width="100%",
        height="100%",
        fill="black" if screen else "white",
    )
    paper = SubElement(
        root,
        "g",
        {"stroke-linejoin": "round"},
        transform=transform,
    )
    if screen:
        paper.set("shape-rendering", "crispEdges")
    fit = None
    if grid and preview_window and preview_png:
        from ._preview_fit import PreviewFit

        fit = PreviewFit.from_png(grid, preview_png)
        if fit:
            fit.prepare_arcs(drawing)
    masks: dict[int, list[str]] = {}
    full_windows: set[int] = set()
    if clip and unit_scale == 1:
        for i, v in enumerate(drawing.views):
            names = []
            if v.window_clip and v.window:
                names.append(f"window{i}")
                parent = SubElement(
                    defs, "clipPath", id=names[-1], clipPathUnits="userSpaceOnUse"
                )
                full = set(v.window) == {(0, 0), (w, 0), (w, h), (0, h)}
                if screen and full:
                    full_windows.add(i)
                points = grid.mask(v.window) if grid else v.window
                if fit and full and len(drawing.views) == 1 and not v.boundary:
                    adjusted = fit.sheet_mask(points)
                    if adjusted != points:
                        parent.set("data-preview-fit", "boundary")
                        points = adjusted
                SubElement(parent, "polygon", points=" ".join(map(_xy, points)))
            if v.boundary:
                names.append(f"shape{i}")
                parent = SubElement(
                    defs, "clipPath", id=names[-1], clipPathUnits="userSpaceOnUse"
                )
                SubElement(
                    parent, "path", {"clip-rule": "evenodd"}, d=_loop(v.boundary)
                )
            masks[i] = names
    scales = _symbol_scales(drawing)
    outline_font = None
    if viewer_font is not None:
        texts = (
            e.geometry.text for e in drawing.entities if isinstance(e.geometry, Text)
        )
        outline_font = OutlineFont(viewer_font, texts)
    lettering = Lettering(
        defs,
        drawing.info,
        font_map,
        shx_fonts,
        viewer_text,
        screen=screen,
        outline_font=outline_font,
        preview_pixel=preview_pixel,
        fit=fit,
    )
    if shx_fonts or outline_font:
        root.set("xmlns:xlink", "http://www.w3.org/1999/xlink")

    def group_key(item: DrawingEntity) -> tuple[int | None, bool]:
        view = item.source.view_index
        # Viewer TrueType labels can extend into the margin when the camera
        # covers the whole sheet. Keep partial windows and explicit shapes.
        overflow = (
            view is not None
            and view in full_windows
            and not shx_fonts
            and isinstance(item.geometry, Text)
        )
        return view, overflow

    triangles = preview_triangles(drawing) if preview_window else {}
    canvas = _Canvas(drawing, defs, base_width, lettering, grid, screen, triangles, fit)
    visibility = ViewerVisibility(drawing, clip) if screen else None
    index = 0
    for (key, overflow), items in groupby(drawing.entities, group_key):
        if key is None:
            group = SubElement(paper, "g", {"data-sheet": str(sheet.id)})
        else:
            v = drawing.views[key]
            group = SubElement(
                paper, "g", {"data-view": str(v.id), "data-mapping": str(v.mapping_id)}
            )
            for name in masks.get(key, []):
                if overflow and name == f"window{key}":
                    continue
                group = SubElement(group, "g", {"clip-path": f"url(#{name})"})
        for item in items:
            placement = item.source.parent_placement
            factor = scales[placement] if placement is not None else 1.0
            parent = group
            if visibility and (reason := visibility.hidden(item)):
                parent = SubElement(
                    group, "g", {"display": "none", "data-viewer-hidden": reason}
                )
            canvas.draw(parent, item, index, factor)
            index += 1
    if not screen:
        _screen_hairlines(defs, paper, vw, vh, view_box)
    return tostring(root, encoding="unicode") + "\n"
