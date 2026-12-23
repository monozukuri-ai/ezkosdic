"""Device coordinates for SVGs fitted to a KOSDIC Viewer client area."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._ir_geometry import _boundary, _inside
from ._svg_common import _n, _xy
from .drawing import (
    XY,
    Arc,
    Circle,
    Drawing,
    DrawingEntity,
    Fill,
    HatchLine,
    Line,
    Polyline,
)

if TYPE_CHECKING:
    from ._preview_pen import HatchPen

# At thumbnail resolution a very short hatch dash is an explicit dot.
DOT_LIMIT = 0.125


def hatch_bounds(fill: Fill) -> tuple[float, float, float, float] | None:
    """Conservative bounds to avoid expanding an entire sheet per small hatch."""
    points: tuple[XY, ...]
    left = bottom = math.inf
    right = top = -math.inf
    for loop in fill.loops:
        for segment in loop:
            g = segment.geometry
            if isinstance(g, (Circle, Arc)):
                x, y = g.center
                r = g.radius
                points = ((x - r, y - r), (x + r, y + r))
            elif isinstance(g, Line):
                points = (g.start, g.end)
            elif isinstance(g, Polyline):
                points = g.points
            else:
                return None
            for x, y in points:
                left, right = min(left, x), max(right, x)
                bottom, top = min(bottom, y), max(top, y)
    return left, bottom, right, top


def dot_clip(fill: Fill, zoom: float) -> Callable[[XY], bool] | None:
    """Test dot centres against small, exact, even-odd hatch boundaries.

    A snapped pixel can overlap the clip mask even when the CAD point
    was outside. Retain the SVG clip for all strokes, including dots.
    """
    if not any(
        abs(v) * zoom < DOT_LIMIT
        for line in fill.pattern_lines
        for v in line.dashes[::2]
    ):
        return None
    loops = hatch_loops(fill, 64)
    if not loops:
        return None

    def contains(point: XY) -> bool:
        return sum(_inside(list(point), loop) for loop in loops) % 2 == 1

    return contains


def hatch_loops(fill: Fill, budget: int) -> list[list[list[float]]] | None:
    """Small closed boundaries made of straight segments and circular arcs."""
    if not fill.closed:
        return None
    loops = []
    for boundary in fill.loops:
        vertices = []
        for segment in boundary:
            curve = segment.geometry
            if not isinstance(curve, (Polyline, Line, Circle, Arc)):
                return None
            if isinstance(curve, Polyline) and len(curve.points) > budget + 1:
                return None
            vertices.extend(_boundary(curve, set()))
            if len(vertices) > budget:
                return None
        if len(vertices) < 3:
            return None
        budget -= len(vertices)
        loops.append(vertices)

    return loops


@dataclass
class ViewerWindow:
    x: float
    y: float
    zoom: float
    cols: int
    rows: int
    thumbnail: bool = False
    remaining_hatch_strokes: int = 65_536
    remaining_hatch_tests: int = 2_000_000
    remaining_dashes: int = 16_384
    remaining_chords: int = 65_536
    r15_curves: bool = False
    pixel_scale: XY = (1.0, 1.0)

    @classmethod
    def fit(cls, size: tuple[int, int], w: float, h: float) -> ViewerWindow:
        if (
            not isinstance(size, tuple)
            or len(size) != 2
            or any(type(n) is not int or not 0 < n < 2**31 for n in size)
        ):
            raise ValueError("viewer_size requires two positive pixel dimensions")
        cols, rows = size
        zoom = min(cols / w, rows / h)
        # Integer device coordinates refer to pixel centres. In particular,
        # the far edge of an exactly fitted sheet is outside the client.
        x = (cols - zoom * w + 1) / 2
        y = (rows + zoom * h + 1) / 2
        return cls(x, y, zoom, cols, rows)

    @classmethod
    def preview(
        cls,
        size: tuple[int, int],
        left: float,
        top: float,
        w: float,
        h: float,
        *,
        centres: bool = False,
        sheetless: bool = False,
    ) -> ViewerWindow:
        """Map paper positions to the saved thumbnail's centred SVG viewBox."""
        cols, rows = size
        zoom = min(cols / w, rows / h)
        x = cols / 2 - (left + w / 2) * zoom
        y = rows / 2 + (top - h / 2) * zoom
        # The KOSDIC 1.1 converter maps both ends of the saved rectangle
        # to pixel centres. Allow small aspect differences in !DP (up to
        # 2% on the short side, bounded in device pixels).
        scale = (1.0, 1.0)
        if centres and min(size) >= 32:
            gap = max(cols - w * zoom, rows - h * zoom)
            if gap <= min(3.0, max(1.5, 0.02 * min(size))):
                scale = ((cols - 1) / (w * zoom), (rows - 1) / (h * zoom))
            elif sheetless:
                # A symbol with no paper can have substantial padding.
                # Inset only the limiting dimension and preserve the aspect.
                span = cols if cols / w <= rows / h else rows
                factor = (span - 1) / span
                scale = (factor, factor)
        return cls(x, y, zoom, cols, rows, thumbnail=True, pixel_scale=scale)

    def transform(self) -> str:
        return f"translate({_n(self.x)} {_n(self.y)}) scale({_n(self.zoom)} {_n(-self.zoom)})"

    def pixel_transform(self) -> str:
        """Map paper coordinates to the inset grid without rounding a curve."""
        sx, sy = self.pixel_scale
        mx = (self.cols / 2 - self.x) / self.zoom
        my = (self.y - self.rows / 2) / self.zoom
        return f"matrix({_n(sx)} 0 0 {_n(sy)} {_n(mx * (1 - sx))} {_n(my * (1 - sy))})"

    def pixel_position(self, p: XY) -> XY:
        """Position in the original device, with pixel centres at half integers."""
        cx, cy = self.cols / 2, self.rows / 2
        sx, sy = self.pixel_scale
        return (
            cx + (self.x + p[0] * self.zoom - cx) * sx,
            cy + (self.y - p[1] * self.zoom - cy) * sy,
        )

    @property
    def pixel_tolerance(self) -> float:
        # !DP corners are rounded to six decimal places. Only consider
        # alternatives close to a pixel boundary, even at extreme zoom.
        return min(0.15, 0.5e-6 * self.zoom * max(self.pixel_scale)) + 1e-8

    def paper_transform(self) -> str:
        """Map device pixel edges back into the uniformly scaled SVG viewBox."""
        unit = 1 / self.zoom
        return f"matrix({_n(unit)} 0 0 {_n(-unit)} {_n(-self.x * unit)} {_n(self.y * unit)})"

    def _hatch_snap(self, p: XY) -> XY:
        if self.pixel_scale == (1.0, 1.0):
            return self.snap(p)
        u, v = self.pixel_position(p)
        return (
            (math.floor(u) + 0.5 - self.x) / self.zoom,
            (self.y - math.floor(v) - 0.5) / self.zoom,
        )

    def snap(self, p: XY) -> XY:
        """Snap the endpoints of a hairline to device pixel centres."""
        u, v = p
        return (
            (math.floor(self.x + u * self.zoom) + 0.5 - self.x) / self.zoom,
            (self.y - math.floor(self.y - v * self.zoom) - 0.5) / self.zoom,
        )

    def mask(self, points: tuple[XY, ...]) -> tuple[XY, ...]:
        """Include both boundary pixels of an axis-aligned camera window."""
        xs = {u for u, _ in points}
        ys = {v for _, v in points}
        if len(xs) != 2 or len(ys) != 2:
            return points
        # A half-covered border stroke can be dimmed or even discarded
        # by an antialiased clip. Extend the mask to the outer pixel edges.
        left, top = min(xs), max(ys)
        half = 0.5 / self.zoom

        def edge(p: XY) -> XY:
            low, high = p[0] == left, p[1] == top
            if self.pixel_scale != (1.0, 1.0):
                # A centre on a device boundary can round either way.
                # Include both candidates, also for one-pixel-wide views.
                u, v = self.pixel_position(p)
                eps = self.pixel_tolerance
                col = math.floor(u - eps if low else u + eps)
                row = math.floor(v - eps if high else v + eps)
                return (
                    (col + (0 if low else 1) - self.x) / self.zoom,
                    (self.y - row - (0 if high else 1)) / self.zoom,
                )
            x, y = self.snap(p)
            return x - half if low else x + half, y + half if high else y - half

        return tuple(map(edge, points))

    def hatch(
        self,
        line: HatchLine,
        bounds: tuple[float, float, float, float] | None,
        contains: Callable[[XY], bool] | None = None,
        corner: Callable[[XY, XY], XY | None] | None = None,
        *,
        pen: HatchPen | None = None,
    ) -> str | None:
        """Expand sparse hatches on the device grid, with a per-sheet budget.

        Browser pattern tiles can lose dots and submillimetre repeat
        distances. Enumerate the visible lattice instead. Dense patterns
        retain the compact SVG pattern representation.
        """
        c, s = math.cos(line.angle), math.sin(line.angle)
        dx, dy = line.offset
        bx, by = line.base
        pitch = c * dy - s * dx
        if not pitch or not self.remaining_hatch_strokes:
            return None
        # Project the visible rectangle onto the hatch normal and tangent.
        left, right = -self.x / self.zoom, (self.cols - self.x) / self.zoom
        bottom, top = (self.y - self.rows) / self.zoom, self.y / self.zoom
        if bounds:
            left, right = max(left, bounds[0]), min(right, bounds[2])
            bottom, top = max(bottom, bounds[1]), min(top, bounds[3])
        if right <= left or top <= bottom:
            return ""
        cx, cy = (left + right) / 2, (bottom + top) / 2
        w, h = right - left, top - bottom
        span = (abs(s) * w + abs(c) * h) / 2 + 1 / self.zoom
        along = (abs(c) * w + abs(s) * h) / 2 + 1 / self.zoom
        mid = ((cy - by) * c - (cx - bx) * s) / pitch
        radius = span / abs(pitch)
        if not math.isfinite(abs(mid) + radius) or abs(mid) > 2**52:
            return None
        low, high = math.ceil(mid - radius), math.floor(mid + radius)
        count = high - low + 1
        dashes = line.dashes
        period = sum(map(abs, dashes))
        if dashes:
            if not period or len(dashes) % 2 or not math.isfinite(2 * along / period):
                return None
            count *= (math.ceil(2 * along / period) + 2) * (len(dashes) // 2)
        if count > min(8192, self.remaining_hatch_strokes):
            return None
        self.remaining_hatch_strokes -= count
        paths = []
        if pen and not dashes:
            tests = pen.cost * count
            if tests > self.remaining_hatch_tests:
                return None
            self.remaining_hatch_tests -= tests
            center = c * (cx - bx) + s * (cy - by)
            for i in range(low, high + 1):
                level = i * pitch
                u, v = bx - s * level, by + c * level
                for j, (a, b) in enumerate(
                    pen.intervals(level, center - along, center + along)
                ):
                    # The first interval is included in the row budget.
                    if j:
                        if not self.remaining_hatch_strokes or count >= 8192:
                            return None
                        self.remaining_hatch_strokes -= 1
                        count += 1
                    paths.append(
                        pen.segment((u + c * a, v + s * a), (u + c * b, v + s * b))
                    )
            return "".join(paths)
        for i in range(low, high + 1):
            x, y = bx + dx * i, by + dy * i
            center = c * (cx - x) + s * (cy - y)
            first, last = center - along, center + along
            if not dashes:
                p = self._hatch_snap((x + c * first, y + s * first))
                q = self._hatch_snap((x + c * last, y + s * last))
                paths.append(f"M{_xy(p)}L{_xy(q)}")
                continue
            if abs(first / period) > 2**52:
                return None
            for j in range(math.floor(first / period), math.floor(last / period) + 1):
                pos = j * period
                for length, gap in zip(dashes[::2], dashes[1::2]):
                    end = pos + abs(length)
                    if end >= first and pos <= last:
                        start = x + c * pos, y + s * pos
                        dot = abs(length) * self.zoom < (
                            DOT_LIMIT if self.thumbnail else 0.05
                        )
                        if dot and contains and not contains(start):
                            pos = end + abs(gap)
                            continue
                        finish = x + c * end, y + s * end
                        if pen:
                            paths.append(pen.segment(start, finish))
                            pos = end + abs(gap)
                            continue
                        p = self._hatch_snap(start)
                        q = self._hatch_snap(finish)
                        if dot and (self.thumbnail or p == q):
                            # A subpixel dot can straddle a pixel boundary.
                            # Colour each occupied pixel fully. A stroke
                            # between the centres would halve the opacity.
                            marks: tuple[XY, ...] = (p,) if p == q else (p, q)
                            if corner and p[0] != q[0] and p[1] != q[1]:
                                turn = corner(p, q)
                                if turn is not None:
                                    marks = (p, turn, q)
                            for u, v in marks:
                                paths.append(
                                    f"M{_xy((u - 0.5 / self.zoom, v))}h{_n(1 / self.zoom)}"
                                )
                        elif p != q:
                            paths.append(f"M{_xy(p)}L{_xy(q)}")
                    pos = end + abs(gap)
        return "".join(paths)


class ViewerVisibility:
    """Display differences observed in Viewer 1.3.001 on multi-view sheets.

    Keep the complete source geometry in the SVG. Only the viewer rendering
    marks these groups as hidden, with the reason on the group itself.
    """

    def __init__(self, drawing: Drawing, clip: bool):
        self.views = drawing.views
        self.hidden_views: dict[int, str] = {}
        self.hidden_frames: dict[int, str] = {}
        self.frozen: set[tuple[int, str]] = set()
        self.shaped: set[int] = set()
        # A view selection omits sheet-only items, including the frames.
        # It may still contain multiple placements of that same view.
        if len({v.id for v in self.views}) < 2:
            return
        models = {v.id: v.model_id for v in self.views}
        # The viewer freezes the layer throughout the shared model.
        for layer in drawing.layers:
            for view in layer.frozen_in:
                if view in models:
                    self.frozen.add((models[view], layer.name))

        if not clip or not any(v.boundary for v in self.views):
            return
        frames: dict[int, int] = {}
        first: dict[int, int] = {}
        for item in drawing.entities:
            src = item.source
            if src.view_index is None:
                frames.setdefault(src.target_id, src.order)
            else:
                first.setdefault(src.view_index, src.order)

        # On a sheet with shape-clipped views the display loop consumes a
        # preceding paper frame. A bare CIRCLE does not form a polygon for
        # this purpose. A standalone circle on paper remains visible.
        used = set()
        framed = any(v.clip_id in frames for v in self.views if v.clip_id is not None)
        for i, v in enumerate(self.views):
            if not v.window_clip or i not in first:
                continue
            if v.clip_id is None and framed:
                # An ordinary rectangular camera next to a framed view
                # does not itself require an explicit shape.
                continue
            if v.boundary:
                self.shaped.add(i)
            if v.clip_id is None or v.clip_id not in frames:
                self.hidden_views[i] = "missing-frame"
            elif frames[v.clip_id] >= first[i]:
                self.hidden_views[i] = "late-frame"
            elif len(v.boundary) == 1 and isinstance(v.boundary[0].geometry, Circle):
                self.hidden_views[i] = "circle-frame"
            else:
                used.add(v.clip_id)
                continue
            if v.clip_id is not None:
                self.hidden_frames[v.clip_id] = self.hidden_views[i]
        for key in used:
            self.hidden_frames.pop(key, None)

    def hidden(self, item: DrawingEntity) -> str | None:
        source = item.source
        view = source.view_index
        if view is None:
            return self.hidden_frames.get(source.target_id)
        if view in self.hidden_views:
            return self.hidden_views[view]
        if (self.views[view].model_id, source.layer) in self.frozen:
            return "frozen-layer"
        g = item.geometry
        if (
            view in self.shaped
            and isinstance(g, Fill)
            and g.solid
            and len(g.loops) == 2
            and all(len(loop) == 1 for loop in g.loops)
        ):
            outer, inner = (loop[0].geometry for loop in g.loops)
            if (
                isinstance(outer, Circle)
                and isinstance(inner, Circle)
                and outer.center == inner.center
            ):
                return "circle-fill"
        return None
