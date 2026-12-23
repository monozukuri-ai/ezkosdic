"""Optional display estimates from a saved !DP thumbnail.

Only choose parameters for existing vector primitives. A document can carry
an older revision of the drawing as its preview, so require local evidence
and keep the ordinary SVG representation when the evidence is ambiguous.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, replace
from functools import cached_property
from io import BytesIO

try:
    import numpy as np
    from PIL import Image, ImageColor
except ImportError as exc:
    raise ImportError("Install ezkosdic[preview] for preview_fit") from exc

from ._preview_pen import Pixel, arc_segments, ellipse_axes, pen_bias
from ._svg_viewer import DOT_LIMIT, ViewerWindow
from .drawing import XY, Arc, Circle, Drawing, Ellipse, Fill, HatchLine, Polyline

_TURNS = (8, 12, 16, 24)
_DENSE_STEPS = 600


def _pen_samples(
    points: np.ndarray, limit: int
) -> tuple[np.ndarray, np.ndarray] | None:
    """Sample each device segment and return the position and direction.

    Count a shared vertex once, at the start of the next segment. Round
    as in the SVG strip, including ties on negative steps.
    """
    delta = np.diff(points, axis=0)
    steps = np.abs(delta).max(axis=1)
    total = int(steps.sum())
    if not 0 < total <= limit:
        return None
    index = np.repeat(np.arange(len(delta)), steps)
    offset = np.arange(total) - (np.cumsum(steps) - steps)[index]
    lower = np.fromiter(
        (pen_bias(dx, dy) < 0 for dx, dy in delta.tolist()), bool, count=len(delta)
    )
    # The repeated indices exclude zero-length chords.
    m = steps[index, None]
    direction = delta[index]
    shift = (2 * direction * offset[:, None] + m - lower[index, None]) // (2 * m)
    return points[index] + shift, direction


class PreviewFit:
    def __init__(
        self, grid: ViewerWindow, ink: np.ndarray, rgb: np.ndarray | None = None
    ):
        self.grid = grid
        self.ink = ink
        self._rgb = rgb
        self.remaining_labels = 32
        self.remaining_curves = 512
        self.remaining_segments = 512
        self.remaining_arc_samples = 500_000
        self.remaining_rim_samples = 65_536
        self._arcs: dict[Arc, Polyline | None] = {}
        self.remaining_pairs = 2_000_000
        self.remaining_hatch_pixels = 4_000_000

    @cached_property
    def edge(self) -> np.ndarray:
        # A chord entirely inside a solid disk is not evidence of a facet.
        padded = np.pad(self.ink, 1, constant_values=True)
        rows, cols = self.ink.shape
        interior = self.ink.copy()
        for y in range(3):
            for x in range(3):
                interior &= padded[y : y + rows, x : x + cols]
        return self.ink & ~interior

    @classmethod
    def from_png(cls, grid: ViewerWindow, png: bytes) -> PreviewFit | None:
        # The reader has already validated the DIB and bounded its pixel count.
        with Image.open(BytesIO(png), formats=["PNG"]) as image:
            if image.size != (grid.cols, grid.rows) or min(image.size) < 8:
                return None
            rgb = np.asarray(image.convert("RGB"))
        corners = rgb[[0, 0, -1, -1], [0, -1, 0, -1]]
        background, votes = Counter(map(tuple, corners)).most_common(1)[0]
        ink = np.any(rgb != background, axis=2)
        if votes < 3 or not 8 <= ink.sum() <= ink.size * 0.4:
            return None
        return cls(grid, ink, rgb)

    def label_ink(self, color: str, x0: int, y0: int, x1: int, y1: int) -> np.ndarray:
        """Separate a coloured label from a touching frame, if possible."""
        crop = self.ink[y0:y1, x0:x1]
        # A monochrome export can retain the original colour in its CAD
        # style. Only narrow the search when that colour really occurs.
        if self._rgb is not None and color != "black" and crop.size <= 65_536:
            rgb = self._rgb[y0:y1, x0:x1]
            same = crop & np.all(rgb == ImageColor.getrgb(color), axis=2)
            if same.any():
                return same
        return crop

    def device(self, pt: XY) -> XY:
        g = self.grid
        return g.x + pt[0] * g.zoom, g.y - pt[1] * g.zoom

    def sheet_mask(self, mask: tuple[XY, ...]) -> tuple[XY, ...]:
        """Resolve a one-pixel margin on a single full-sheet window.

        Rounded sheet extents can cut off a hairline at the edge of the
        thumbnail. Only include the outermost row or column if a stroke
        runs along it. Keep larger margins and all interior clips.
        """
        g = self.grid
        if g.pixel_scale == (1.0, 1.0):
            return mask

        def stroke(line: np.ndarray) -> bool:
            return bool(np.any(line[:-2] & line[1:-1] & line[2:]))

        # The mask already lies on device pixel edges, in paper units.
        xs, ys = zip(*mask)
        left, right = min(xs), max(xs)
        top, bottom = max(ys), min(ys)
        u, v = self.device((left, top))
        r, b = self.device((right, bottom))
        dx: dict[float, float] = {}
        dy: dict[float, float] = {}
        if abs(u - 1) < 1e-6 and stroke(self.ink[:, 0]):
            dx[left] = -g.x / g.zoom
        if abs(r - g.cols + 1) < 1e-6 and stroke(self.ink[:, -1]):
            dx[right] = (g.cols - g.x) / g.zoom
        if abs(v - 1) < 1e-6 and stroke(self.ink[0]):
            dy[top] = g.y / g.zoom
        if abs(b - g.rows + 1) < 1e-6 and stroke(self.ink[-1]):
            dy[bottom] = (g.y - g.rows) / g.zoom
        return tuple((dx.get(x, x), dy.get(y, y)) for x, y in mask)

    def segment(
        self, starts: list[Pixel], ends: list[Pixel]
    ) -> tuple[Pixel, Pixel] | None:
        """Resolve rounding ties only when one line is clearly supported."""
        if not self.remaining_segments:
            return None
        self.remaining_segments -= 1
        best = second = 0.0
        result = None
        for a in starts:
            for b in ends:
                x, y = a
                u, v = b
                length = max(abs(u - x), abs(v - y))
                if length < 4:
                    continue
                n = min(32, length)
                bias = length - int(pen_bias(u - x, v - y) < 0)
                hits = 0
                for j in range(n + 1):
                    step = round(j * length / n)
                    col = x + (2 * (u - x) * step + bias) // (2 * length)
                    row = y + (2 * (v - y) * step + bias) // (2 * length)
                    if 0 <= col < self.grid.cols and 0 <= row < self.grid.rows:
                        hits += int(self.ink[row, col])
                score = hits / (n + 1)
                if score > best:
                    best, second = score, best
                    result = a, b
                else:
                    second = max(second, score)
        return result if best >= 0.8 and best - second >= 0.2 else None

    def reverse_ties(self, a: Pixel, b: Pixel) -> bool:
        """Check whether a straight stroke was traversed the other way.

        Compare only the repeated halfway positions that change under
        reversal. Endpoints, width and all other samples are identical.
        """
        if not self.remaining_segments:
            return False
        dx, dy = b[0] - a[0], b[1] - a[1]
        count = math.gcd(dx, dy)
        if count < 3 or not dx or not dy:
            return False
        bias = pen_bias(dx, dy)
        if bias == pen_bias(-dx, -dy):
            return False
        self.remaining_segments -= 1
        steep = abs(dy) > abs(dx)
        n = min(16, count)
        votes = 0
        for i in range(n):
            # One tie at the midpoint of each reduced step sequence.
            t = 2 * (i * count // n) + 1
            x = a[0] + t * dx // (2 * count)
            y = a[1] + t * dy // (2 * count)
            u, v = x + int(steep), y + int(not steep)
            if 0 <= x and u < self.grid.cols and 0 <= y and v < self.grid.rows:
                votes += int(self.ink[v, u]) - int(self.ink[y, x])
        return (votes if bias < 0 else -votes) >= 0.8 * n

    def _near(self, points: np.ndarray) -> np.ndarray:
        """Distance to foreground pixel centres in a small neighbourhood."""
        nx, ny = self.grid.cols, self.grid.rows
        x, y = points.T
        col, row = np.floor(points).astype(int).T
        best = np.full(len(x), 4.0)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                u, v = col + dx, row + dy
                valid = (u >= 0) & (u < nx) & (v >= 0) & (v < ny)
                valid[valid] &= self.edge[v[valid], u[valid]]
                dist = (x - u - 0.5) ** 2 + (y - v - 0.5) ** 2
                np.minimum(best, dist, out=best, where=valid)
        return np.sqrt(best)

    def prepare_arcs(self, drawing: Drawing) -> None:
        """Use consistent neighbours to disambiguate arcs over a hatch."""
        groups: dict[tuple[int | None, int | None, str], list[Arc]] = {}
        for item in drawing.entities:
            curve, style, src = item.geometry, item.style, item.source
            if not isinstance(curve, Arc) or curve in self._arcs:
                continue
            if (
                style.dashes
                or (style.line_width or 0) > 0
                or src.blanked
                or any(pair != (0, 0) for pair in src.segment_widths)
            ):
                continue
            key = src.view_index, src.parent_placement, src.layer
            groups.setdefault(key, []).append(curve)
            self._arcs[curve] = self._choose(curve)
            if len(self._arcs) >= 512:
                break
        for arcs in groups.values():
            votes = [
                {n for n in _TURNS if arc_segments(a.sweep, n) == len(path.points) - 1}
                for a in arcs
                if (path := self._arcs[a])
            ]
            if len(votes) < 2 or len(common := set.intersection(*votes)) != 1:
                continue
            turn = common.pop()
            for a in arcs:
                if self._arcs[a] is None:
                    self._arcs[a] = self._choose(a, turn)

    def chords(self, curve: Circle | Arc) -> Polyline | None:
        if isinstance(curve, Arc) and curve in self._arcs:
            return self._arcs[curve]
        return self._choose(curve)

    def _choose(self, curve: Circle | Arc, turn: int | None = None) -> Polyline | None:
        """Choose between a smooth curve and uniform, inscribed chords."""
        if not self.remaining_curves:
            return None
        theta, sweep = (
            (curve.start_angle, curve.sweep)
            if isinstance(curve, Arc)
            else (0.0, math.tau)
        )
        if not math.isfinite(theta) or not 0 < abs(sweep) <= math.tau + 1e-7:
            return None
        # Legacy CAD screen resolutions, expressed as segments per turn.
        # Only consider alternatives that move the ink by at least a pixel.
        radius = curve.radius * self.grid.zoom
        turns = (turn,) if turn else _TURNS
        counts = sorted({arc_segments(sweep, n) for n in turns})
        if (
            not math.isfinite(radius)
            or radius * (1 - math.cos(sweep / counts[0] / 2)) < 1
        ):
            return None
        self.remaining_curves -= 1
        n = int(min(256, max(16, radius * abs(sweep))))
        t = (np.arange(n) + 0.5) / n
        angles = theta + t * sweep
        arc = self.device(curve.center) + radius * np.column_stack(
            (np.cos(angles), -np.sin(angles))
        )
        limit = self.grid.cols, self.grid.rows
        visible = np.all((arc >= 0) & (arc < limit), axis=1)
        if not turn and visible.sum() < n * 0.75:
            return None
        # The analytic arc can leave the viewport even when the entire
        # chord is visible. Check each candidate in its own coordinates.
        smooth = np.full(n, 2.0)
        smooth[visible] = self._near(arc[visible])
        if not turn and np.mean(smooth <= 1.25) > 0.92:
            return None
        # The farthest point of a pixel from its centre is half a diagonal.
        best = math.sqrt(0.5)
        result = None
        cx, cy = curve.center
        for count in counts:
            if radius * (1 - math.cos(sweep / count / 2)) < 1:
                continue
            vertices = tuple(
                (cx + curve.radius * math.cos(a), cy + curve.radius * math.sin(a))
                for a in (theta + j * sweep / count for j in range(count + 1))
            )
            xy = np.array(list(map(self.device, vertices)))
            index = (count * t).astype(int)
            frac = (count * t - index)[:, None]
            chord = xy[index] * (1 - frac) + xy[index + 1] * frac
            # Exclude shared vertices when testing the gain in support.
            useful = np.linalg.norm(arc - chord, axis=1) > 0.75
            if useful.sum() < 8 or not np.all((chord >= 0) & (chord < limit)):
                continue
            straight = self._near(chord)
            if (
                straight.mean() < best
                and np.mean(straight <= 1.25) >= (0.96 if turn else 0.9)
                and (smooth - straight)[useful].mean() > (0.12 if turn else 0.4)
            ):
                best = straight.mean()
                if isinstance(curve, Circle):
                    result = Polyline(vertices[:-1], True)
                else:
                    result = Polyline(vertices, False)
        return result

    def _smooth_pen(
        self, start: float, sweep: float, center: XY, axes: np.ndarray, length: float
    ) -> int:
        """Estimate edge hits minus misses for the existing crisp SVG arc."""
        # Sample at least twice per pixel and check neighbouring centres
        # within half a pixel. Count each device pixel only once.
        theta = start + sweep * np.linspace(0, 1, int(2 * length) + 2)
        xy = center + np.column_stack((np.cos(theta), np.sin(theta))) @ axes
        x, y = xy[:, :1], xy[:, 1:]
        u = np.floor(x).astype(np.int64) + (-1, 0, 1, 0, 0)
        v = np.floor(y).astype(np.int64) + (0, 0, 0, -1, 1)
        near = (u + 0.5 - x) ** 2 + (v + 0.5 - y) ** 2 <= 0.25
        near &= (0 <= u) & (u < self.grid.cols) & (0 <= v) & (v < self.grid.rows)
        indices = np.unique(v[near] * self.grid.cols + u[near])
        return 2 * int(np.count_nonzero(self.edge.ravel()[indices])) - len(indices)

    def fine_curve(self, curve: Circle | Arc | Ellipse) -> tuple[Pixel, ...] | None:
        """Check the device pen along a finely subdivided hairline.

        Only consider deviations below one pixel before quantisation.
        Circular arcs use equal steps per quadrant. Ellipses may have
        an odd number of steps around a full turn.
        """
        if self.grid.pixel_scale == (1.0, 1.0) or not self.remaining_arc_samples:
            return None
        elliptical = isinstance(curve, Ellipse)
        if isinstance(curve, Ellipse):
            projected = ellipse_axes(self.grid, curve)
            if not projected:
                return None
            u, v, radius = projected
            axes = np.array((u, v))
            theta, sweep = curve.start_param, curve.sweep
        else:
            theta, sweep = (
                (curve.start_angle, curve.sweep)
                if isinstance(curve, Arc)
                else (0.0, math.tau)
            )
            scale = self.grid.zoom * curve.radius
            sx, sy = self.grid.pixel_scale
            radius = scale * max(sx, sy)
            axes = np.array(((scale * sx, 0.0), (0.0, -scale * sy)))
        center = self.grid.pixel_position(curve.center)
        length = radius * abs(sweep)
        if (
            not math.isfinite(theta)
            or not 0 < abs(sweep) <= math.tau + 1e-7
            or not 5 <= radius <= 4096
            or not 14 <= length <= 2048
            or not all(abs(v) < 2**30 for v in center)
        ):
            return None
        # A second family of saved curves has a sagitta near 0.01 px.
        # Rounding those vertices still affects the intermediate pixels.
        # Bound both searches and charge for every candidate's vertices.
        step = 1 if elliptical else 4
        candidates = {arc_segments(sweep, n) for n in range(12, 241, step)}
        counts = []
        for n in sorted(candidates):
            sagitta = radius * (1 - math.cos(sweep / (2 * n)))
            coarse = 0.04 <= sagitta <= 0.125 if elliptical else 0.04 <= sagitta < 1
            if (n <= 104 and coarse) or 1 / 160 <= sagitta <= 0.01:
                counts.append((n, sagitta))
        # Some saved arcs have a fixed, very fine subdivision independent
        # of their sweep. Test it only when consecutive vertices can be
        # at most one device cell apart in either coordinate.
        dense = not elliptical and length <= _DENSE_STEPS
        if dense:
            counts.append((_DENSE_STEPS, 0.0))
        cost = sum(math.ceil(length) + n for n, _ in counts)
        if not isinstance(curve, Circle):
            cost += 5 * (int(2 * length) + 2)
        if not counts or cost > self.remaining_arc_samples:
            return None
        self.remaining_arc_samples -= cost
        # The extra ellipse candidates can line up with other edges in a
        # crowded symbol. Require nearly complete support in that case.
        best = 0.98 if elliptical else 0.8
        pixels = 0
        selected = None
        for n, sagitta in counts:
            if best == 1 and n != _DENSE_STEPS:
                continue
            angles = theta + np.arange(n + 1) * (sweep / n)
            xy = center + np.column_stack((np.cos(angles), np.sin(angles))) @ axes
            points = np.floor(xy + 1e-8).astype(np.int64)
            if abs(sweep) == math.tau:
                points[-1] = points[0]
            if n == _DENSE_STEPS:
                # Repeated vertices in a single pixel add no ink.
                keep = np.any(points[1:] != points[:-1], axis=1)
                points = points[np.r_[True, keep]]
                samples = points[:-1]
                if len(samples) < length:
                    continue
            else:
                pen = _pen_samples(points, math.ceil(length) + n)
                if pen is None:
                    continue
                samples, _ = pen
            total = len(samples)
            x, y = samples.T
            visible = (0 <= x) & (x < self.grid.cols) & (0 <= y) & (y < self.grid.rows)
            support = int(np.count_nonzero(self.edge[y[visible], x[visible]])) / total
            # Coarser steps can displace more than half a pixel. Demand
            # at least 90% support and prefer a close, finer alternative.
            if sagitta > 0.5:
                support -= 0.1
            if n == _DENSE_STEPS:
                # Dense chords can visit both sides of a pixel corner.
                # Require nearly complete edge support and a clear gain
                # in hits minus misses over the less dense alternative.
                if support < 0.98 or (
                    selected is not None
                    and (2 * support - 1) * total
                    <= (2 * best - 1) * pixels + 0.05 * total
                ):
                    continue
            elif support <= best:
                continue
            best = support
            selected, pixels = points, total
        if selected is None:
            return None
        if not isinstance(curve, Circle):
            # Short overlapping arcs can support several subdivisions.
            # Require a clear gain over the smooth, one-pixel SVG pen.
            smooth = self._smooth_pen(theta, sweep, center, axes, length)
            if (2 * best - 1) * pixels <= smooth + 0.05 * pixels:
                return None
        return tuple((int(x), int(y)) for x, y in selected)

    def polygon_rim(self, fill: Fill) -> tuple[list[tuple[Pixel, ...]], bool] | None:
        """Test a one-pixel outline around every ring of a solid fill.

        Require support along the entire boundary. Only snap the interior
        when the outside of the proposed contour is mostly clear. An
        outline can also meet a wider stroke, a hole or another polygon.
        """
        grid = self.grid
        if (
            grid.pixel_scale == (1.0, 1.0)
            or not fill.closed
            or not fill.solid
            or fill.pattern_lines
            or not 1 <= len(fill.loops) <= 16
        ):
            return None
        rings = []
        clear = True
        for loop in fill.loops:
            if len(loop) != 1 or not isinstance(curve := loop[0].geometry, Polyline):
                return None
            count = len(curve.points)
            if not curve.closed or not 3 <= count <= min(
                64, self.remaining_rim_samples
            ):
                return None
            self.remaining_rim_samples -= count
            xy = np.floor(np.array(list(map(grid.pixel_position, curve.points))) + 1e-8)
            if not np.all((xy >= 0) & (xy < (grid.cols, grid.rows))):
                return None
            points = xy.astype(np.int64)
            if not np.array_equal(points[0], points[-1]):
                points = np.vstack((points, points[0]))
            x, y = points.T
            area = int(x[:-1] @ y[1:] - y[:-1] @ x[1:])
            if not area:
                return None
            pen = _pen_samples(points, min(self.remaining_rim_samples, 2048))
            if pen is None:
                return None
            samples, directions = pen
            n = len(samples)
            self.remaining_rim_samples -= n
            x, y = samples.T
            if (
                n < 12
                or not np.all(self.ink[y, x])
                or 4 * np.count_nonzero(self.edge[y, x]) < n
            ):
                return None
            rings.append(tuple((int(u), int(v)) for u, v in points))
            if clear:
                # Step one pixel outwards across the minor axis of each
                # segment, taking the winding of this ring into account.
                dx, dy = directions.T
                steep = np.abs(dx) < np.abs(dy)
                sign = 1 if area > 0 else -1
                u = x + sign * np.sign(dy) * steep
                v = y - sign * np.sign(dx) * ~steep
                valid = (0 <= u) & (u < grid.cols) & (0 <= v) & (v < grid.rows)
                outside = int(np.count_nonzero(self.ink[v[valid], u[valid]]))
                clear = 10 * outside <= n
        return rings, clear

    def dot_corner(self, p: XY, q: XY) -> XY | None:
        """Resolve the crossing order of a dot straddling two pixel edges."""
        # The snapped ends are already on the fitted lattice. Between
        # diagonally adjacent pixels the pen may visit one of two corners.
        # Only connect them when the endpoints and a unique turn agree.
        x, y = map(math.floor, self.device(p))
        u, v = map(math.floor, self.device(q))
        if (
            abs(x - u) != 1
            or abs(y - v) != 1
            or min(x, y, u, v) < 0
            or max(x, u) >= self.grid.cols
            or max(y, v) >= self.grid.rows
            or not self.ink[y, x]
            or not self.ink[v, u]
            or self.ink[y, u] == self.ink[v, x]
        ):
            return None
        return (q[0], p[1]) if self.ink[y, u] else (p[0], q[1])

    def hatch_phases(
        self, fill: Fill, bounds: tuple[float, float, float, float] | None
    ) -> dict[int, HatchLine]:
        """Recover a single repeat origin per family in sparse sand hatches."""
        lines = fill.pattern_lines
        zoom = self.grid.zoom
        if (
            bounds is None
            or not 2 <= len(lines) <= 64
            or not self.remaining_pairs
            or not self.grid.remaining_hatch_strokes
            or not self.remaining_hatch_pixels
            or any(
                not line.dashes
                or len(line.dashes) > 32
                or len(line.dashes) % 2
                or any(abs(v) * zoom >= DOT_LIMIT for v in line.dashes[::2])
                for line in lines
            )
        ):
            return {}
        x0, y1 = self.device((bounds[0], bounds[1]))
        x1, y0 = self.device((bounds[2], bounds[3]))
        if not all(map(math.isfinite, (x0, y1, x1, y0))):
            return {}
        x, y = max(0, math.floor(x0)), max(0, math.floor(y0))
        u = min(self.grid.cols, math.ceil(x1))
        v = min(self.grid.rows, math.ceil(y1))
        if u <= x or v <= y:
            return {}
        crop = self.ink[y:v, x:u]
        if crop.size > self.remaining_hatch_pixels:
            return {}
        self.remaining_hatch_pixels -= crop.size
        n = int(crop.sum())
        if not 8 <= n <= min(512, crop.size * 0.05):
            return {}
        cost = len(lines) * n * n
        if cost > self.remaining_pairs:
            return {}
        self.remaining_pairs -= cost
        row, col = np.nonzero(crop)
        points = np.column_stack((col + x + 0.5, row + y + 0.5))
        # Recover the common paper scale before resolving staggered rows.
        mid = np.array((self.grid.cols, self.grid.rows)) / 2
        points = (points - mid) / self.grid.pixel_scale + mid
        families = []
        for line in lines:
            family = _DotFamily.create(line, self.device(line.base), zoom)
            if family is None:
                return {}
            families.append(family)
        # Subtract known, multi-dot repeats first. Then consider the
        # most frequent single-dot lattices before the sparse ones.
        all_points = points
        result = {}
        sparse = []
        for family in sorted(families, key=lambda f: f.area):
            if len(points) < 2:
                break
            if len(family.line.dashes) > 2:
                points = family.remove_known(points)
                continue
            match = family.match(points)
            if match is None:
                sparse.append(family)
                continue
            phase, matched = match
            points = points[~matched]
            if np.linalg.norm(phase) > 0.5:
                phase = family.refine(phase, all_points, self.grid.pixel_scale)
                result[family.line.id] = family.translated(phase)
        # Reject coincidences with line work, text or a stale thumbnail.
        if len(points) > 0.2 * n:
            return {}
        if len(result) >= 2 and len(points) <= 0.1 * n:
            result.update(_remaining_pairs(sparse, points, crop.size))
        return result


@dataclass
class _DotFamily:
    """Coordinates in pixels along and across one hatch family."""

    line: HatchLine
    origin: XY
    zoom: float
    frame: np.ndarray
    shift: float
    pitch: float
    period: float

    @classmethod
    def create(cls, line: HatchLine, origin: XY, zoom: float) -> _DotFamily | None:
        c, s = math.cos(line.angle), math.sin(line.angle)
        dx, dy = line.offset
        shift = (dx * c + dy * s) * zoom
        pitch = (dy * c - dx * s) * zoom
        period = sum(map(abs, line.dashes)) * zoom
        if (
            not 4 <= min(abs(pitch), period)
            or not abs(shift) + abs(pitch) + period <= 2**40
            or not all(abs(v) <= 2**40 for v in origin)
        ):
            return None
        frame = np.array(((c, -s), (-s, -c)))
        return cls(
            line, origin, zoom, frame, math.remainder(shift, period), pitch, period
        )

    @property
    def area(self) -> float:
        return abs(self.pitch) * self.period if len(self.line.dashes) == 2 else 0.0

    def residue(self, xy: np.ndarray) -> np.ndarray:
        """Remove whole rows with their stagger, then whole dash periods."""
        row = np.rint(xy[..., 1] / self.pitch)
        along = xy[..., 0] - self.shift * row
        return np.stack(
            (
                along - self.period * np.rint(along / self.period),
                xy[..., 1] - self.pitch * row,
            ),
            axis=-1,
        )

    def translated(self, phase: np.ndarray) -> HatchLine:
        # Transform back to the paper axes and undo the device y flip.
        dx, dy = phase @ self.frame / self.zoom
        x, y = self.line.base
        return replace(self.line, base=(float(x + dx), float(y - dy)))

    def remove_known(self, points: np.ndarray) -> np.ndarray:
        positions = np.cumsum([0.0, *map(abs, self.line.dashes)])[:-1:2] * self.zoom
        offsets = np.column_stack((positions, np.zeros_like(positions)))
        local = (points - self.origin) @ self.frame
        d = self.residue(local[:, None, :] - offsets)
        return points[np.min(np.sum(d * d, axis=2), axis=1) > 1.25**2]

    def match(
        self, points: np.ndarray, *, pair: bool = False
    ) -> tuple[np.ndarray, np.ndarray] | None:
        # Positions in one family differ by integer lattice vectors. Vote
        # on their common origin, accounting for wrap at cell edges.
        local = (points - self.origin) @ self.frame
        phases = self.residue(local)
        delta = self.residue(phases[None, :, :] - phases[:, None, :])
        distance = np.sum(delta * delta, axis=2)
        if pair:
            # Require a single pair of distinct nodes. Multiple pixels
            # of the same dot can give more than one vote for the pair.
            separate = (
                np.sum((points[None, :, :] - points[:, None, :]) ** 2, axis=2) > 4
            )
            nearby = np.any(separate & (distance <= 1.25**2), axis=1)
            if not nearby.any():
                return None
            j = np.flatnonzero(nearby)[0]
        else:
            j = np.maximum(1.25**2 - distance, 0).sum(axis=1).argmax()
            nearby = distance[j] <= 1.25**2
            if nearby.sum() < 3:
                return None
        phase = phases[j] + delta[j, nearby].mean(axis=0)
        errors = self.residue(phases - phase)
        matched = np.sum(errors * errors, axis=1) <= 1.1**2
        x, y = (local[matched] - phase).T
        rows = np.rint(y / self.pitch)
        cols = np.rint((x - rows * self.shift) / self.period)
        count = len(set(zip(rows, cols)))
        if pair:
            if count != 2 or not matched[nearby].all():
                return None
        elif count < 3:
            return None
        return phase, matched

    def refine(self, phase: np.ndarray, points: np.ndarray, scale: XY) -> np.ndarray:
        """Resolve the pixel intervals of both ends of a subpixel dash."""
        # Overlapping lattices may share pixels. Once a family has been
        # identified, include those pixels in the subpixel measurement.
        local = (points - self.origin) @ self.frame - phase
        errors = (self.residue(local) @ self.frame) * scale
        close = np.all(np.abs(errors) < 0.75, axis=1)
        x, y = local[close].T
        rows = np.rint(y / self.pitch)
        cols = np.rint((x - self.shift * rows) / self.period)
        nodes, idx = np.unique(
            np.column_stack((rows, cols)), axis=0, return_inverse=True
        )
        if len(nodes) < 3:
            return phase
        # Each lattice node occupies one or two pixel rows and columns.
        # Constrain both endpoints to their observed pixel on each axis.
        first = np.full((len(nodes), 2), np.inf)
        last = np.full_like(first, -np.inf)
        np.minimum.at(first, idx.ravel(), errors[close])
        np.maximum.at(last, idx.ravel(), errors[close])
        vector = self.frame[0] * abs(self.line.dashes[0]) * self.zoom * scale
        first -= np.minimum(0, vector)
        last -= np.maximum(0, vector)
        low = np.maximum(first, last) - 0.5
        high = np.minimum(first, last) + 0.5
        valid = np.all(low < high, axis=1)
        if valid.sum() < 3:
            return phase
        low, high = low[valid], high[valid]
        shift = np.array([_best_shift(a, b) for a, b in zip(low.T, high.T)])
        before = np.all((low < 0) & (high > 0), axis=1)
        after = np.all((low < shift) & (shift < high), axis=1)
        if after.sum() > before.sum():
            return phase + (shift / scale) @ self.frame
        return phase


def _best_shift(low: np.ndarray, high: np.ndarray) -> float:
    """Pick the most supported subpixel shift, preferring no change."""
    edges = np.sort(np.concatenate((low, high)))
    mid = (edges[1:] + edges[:-1]) / 2
    options = np.append(0.0, mid[np.abs(mid) <= 1 / 3])
    # Counts change only at interval endpoints. A small tie-breaker
    # prefers the least displacement without changing the winning count.
    votes = np.searchsorted(np.sort(low), options) - np.searchsorted(
        np.sort(high), options, side="right"
    )
    return float(options[np.argmax(votes - np.abs(options))])


def _remaining_pairs(
    families: list[_DotFamily], points: np.ndarray, area: int
) -> dict[int, HatchLine]:
    """Resolve sparse pairs only as a unique partition of the remaining dots.

    A pair alone is weak evidence. Require several different lattices,
    with no shared votes, after other families already explain 90% of the
    ink. Never infer a dense lattice from a pair or move a singleton.
    """
    if not 2 <= len(families) <= 8 or not 2 * len(families) <= len(points) <= 32:
        return {}
    result = {}
    used = np.zeros(len(points), dtype=bool)
    for family in families:
        if area > 6 * family.area:
            return {}
        match = family.match(points, pair=True)
        if match is None:
            return {}
        phase, matched = match
        if np.any(used & matched):
            return {}
        used |= matched
        if np.linalg.norm(phase) > 0.5:
            result[family.line.id] = family.translated(phase)
    return result if np.count_nonzero(~used) <= 1 else {}
