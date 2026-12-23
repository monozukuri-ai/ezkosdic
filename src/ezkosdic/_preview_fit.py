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
    from PIL import Image
except ImportError as exc:
    raise ImportError("Install ezkosdic[preview] for preview_fit") from exc

from ._svg_viewer import DOT_LIMIT, ViewerWindow
from .drawing import XY, Arc, Circle, Drawing, Fill, HatchLine, Polyline

_TURNS = (8, 12, 16, 24)


def _segments(sweep: float, per_turn: int) -> int:
    return max(1, math.floor(abs(sweep) * per_turn / math.tau + 0.5))


class PreviewFit:
    def __init__(self, grid: ViewerWindow, ink: np.ndarray):
        self.grid = grid
        self.ink = ink
        self.remaining_labels = 32
        self.remaining_curves = 512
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
        return cls(grid, ink)

    def device(self, pt: XY) -> XY:
        g = self.grid
        return g.x + pt[0] * g.zoom, g.y - pt[1] * g.zoom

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
                {n for n in _TURNS if _segments(a.sweep, n) == len(path.points) - 1}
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
        counts = sorted({_segments(sweep, n) for n in turns})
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
