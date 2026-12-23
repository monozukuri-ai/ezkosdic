"""Register whole SHX runs against a saved KOSCAD display."""

from __future__ import annotations

import math
from collections import Counter
from functools import cached_property
from itertools import product

import numpy as np

from ._preview_fit import PreviewFit
from ._preview_live import _isolated
from ._shx import Glyph
from .drawing import Text

_Cell = tuple[float, float, float, float, float]


def _measured_pen(ink: np.ndarray, xy: np.ndarray, nominal: float) -> int | None:
    """Estimate pen width by agreement of short cross sections at the strokes."""
    x, y = np.floor(xy).astype(int).T
    rows, cols = ink.shape
    widths = []
    for dx, dy in ((1, 0), (0, 1)):
        size = np.zeros(len(x), dtype=int)
        for direction in (-1, 1):
            inside = np.ones(len(x), dtype=bool)
            for step in range(math.ceil(nominal * 1.5) + 1):
                u, v = x + direction * step * dx, y + direction * step * dy
                inside &= (u >= 0) & (u < cols) & (v >= 0) & (v < rows)
                inside[inside] &= ink[v[inside], u[inside]]
                size += inside
        widths.append(size - 1)  # Both directions started on the same pixel.
    short = np.minimum(*widths)
    valid = short[short > 0]
    if len(valid) < max(10, 0.6 * len(x)):
        return None
    width, count = Counter(map(int, valid)).most_common(1)[0]
    if count < 0.5 * len(valid) or not 0.75 * nominal <= width <= 4 / 3 * nominal:
        return None
    return width


class StrokeFit:
    def __init__(self, fit: PreviewFit):
        self.fit = fit
        self.remaining = 32
        self.remaining_columns = 32

    @cached_property
    def _field(self) -> np.ndarray:
        """Signed distance to ink, truncated beyond the width of a pen."""

        # A short chamfer transform favours centring the supplied strokes
        # inside thick ink. Padding keeps opposite image edges independent.
        def distance(mask: np.ndarray) -> np.ndarray:
            d = np.where(mask, np.float32(0), np.float32(6))
            for _ in range(5):
                p = np.pad(d, 1, mode="edge")
                for u, v in (
                    (0, 1),
                    (1, 0),
                    (0, -1),
                    (-1, 0),
                    (1, 1),
                    (1, -1),
                    (-1, 1),
                    (-1, -1),
                ):
                    neighbour = p[
                        1 + v : 1 + v + d.shape[0], 1 + u : 1 + u + d.shape[1]
                    ]
                    np.minimum(d, neighbour + (1.4142 if u and v else 1), out=d)
            return d

        ink = self.fit.ink
        result = distance(ink)
        result -= distance(~ink)
        result += np.where(ink, np.float32(0.5), np.float32(-0.5))
        return result

    def _lookup(self, xy: np.ndarray) -> np.ndarray:
        """Bilinear samples at device coordinates, including pixel centres."""
        f = self._field
        rows, cols = f.shape
        x, y = xy[..., 0] - 0.5, xy[..., 1] - 0.5
        ix = np.clip(x, 0, cols - 2).astype(int)
        iy = np.clip(y, 0, rows - 2).astype(int)
        u = np.clip(x - ix, 0, 1)
        v = np.clip(y - iy, 0, 1)
        a = f[iy, ix] * (1 - u) + f[iy, ix + 1] * u
        b = f[iy + 1, ix] * (1 - u) + f[iy + 1, ix + 1] * u
        inside = (x >= -0.5) & (y >= -0.5) & (x < cols - 0.5) & (y < rows - 0.5)
        return np.where(inside, a * (1 - v) + b * v, 20)

    def _footprint(self, xy: np.ndarray, radius: float) -> tuple[int, int]:
        """Count distinct foreground and total pixels covered by the pen."""
        ink = self.fit.ink
        rows, cols = ink.shape
        extent = math.ceil(radius)
        grid = np.arange(-extent, extent + 1)
        offsets = np.stack(np.meshgrid(grid, grid), axis=-1).reshape(-1, 2)
        pixels = np.floor(xy).astype(int)[:, None, :] + offsets
        near = np.sum((pixels + 0.5 - xy[:, None, :]) ** 2, axis=2) <= radius**2
        x, y = pixels[near].T
        valid = (x >= 0) & (y >= 0) & (x < cols) & (y < rows)
        indices = np.unique(y[valid] * cols + x[valid])
        return int(ink.ravel()[indices].sum()), len(indices)

    def _refine_cell(self, t: Text, glyph: Glyph, cell: _Cell, h: float) -> _Cell:
        """Balance both edges of thick, isolated letters after centreline fitting."""
        x, y, width, cap, pen = cell
        nominal = pen * h
        if not 4 <= nominal <= 10 or len(glyph.samples) < 10:
            return cell
        c, s = math.cos(t.rotation), math.sin(t.rotation)
        frame = np.array(((c, -s), (-s, -c))) * h
        samples = np.asarray(glyph.samples)
        local = samples * (width / glyph.advance, cap) + (x, y)
        xy = local @ frame + self.fit.device(t.insert)
        size = (self.fit.grid.cols - 1, self.fit.grid.rows - 1)
        if not np.all((xy >= 1) & (xy < size)):
            return cell
        measured = _measured_pen(self.fit.ink, xy, nominal)
        if measured is None:
            return cell
        # Allow for quantisation at pixel centres (variance 1/12 per axis).
        radius = math.sqrt((measured / 2) ** 2 + 1 / 6)
        heading = np.array((c, -s))
        axis = (samples[:, 0] / glyph.advance - 0.5)[:, None] * heading
        limit = min(0.11 * h, 0.22 * width * h)
        best = None
        for dw in (0, -1, 1, -2, 2, -limit, limit, -limit / 2, limit / 2):
            if abs(dw) > limit:
                continue
            for offset in (0, -0.5, 0.5):
                hit, total = self._footprint(xy + axis * dw + heading * offset, radius)
                # Minimise symmetric difference, with ties favouring no move.
                score = 2 * hit - total
                if best is None or score > best:
                    best = score
                    dx, change = offset, dw
        delta = max(-0.5, min(0.5, measured - nominal))
        return x + (dx - change / 2) / h, y, width + change / h, cap, pen + delta / h

    def columns(
        self, t: Text, glyph: Glyph, cell: _Cell
    ) -> list[tuple[str, float, float]] | None:
        """Refine the heights of two separate parts of a BIGFONT syllable."""
        x, y, w, cap, pen = cell
        h = t.height * self.fit.grid.zoom
        if (
            not glyph.columns
            or not self.remaining_columns
            or not 20 <= h <= 135
            or not 1.5 <= pen * h <= 9
            or t.rotation
            or t.slant
            or t.mirrored
        ):
            return None
        a, b, left, right = glyph.columns
        scale = w * h / glyph.advance
        if (b - a) * scale < pen * h + 1:
            return None
        self.remaining_columns -= 1
        cx, cy = self.fit.device(t.insert)
        origin = cx + x * h, cy - y * h
        samples = np.array(glyph.samples)
        xy = samples * (scale, -cap * h) + origin
        if not np.isfinite(xy).all():
            return None
        pad = (0.16 + pen / 2) * h
        first, last = xy.min(0) - pad, xy.max(0) + pad
        if min(first) < 0 or not np.all(
            last < (self.fit.grid.cols, self.fit.grid.rows)
        ):
            return None
        x0, y0 = np.floor(first).astype(int)
        x1, y1 = np.ceil(last).astype(int)
        region = _isolated(self.fit.ink[y0:y1, x0:x1])
        if not region:
            return None
        col, row, _ = region
        ref = np.column_stack((col + x0 + 0.5, row + y0 + 0.5))
        middle = origin[0] + (a + b) * scale / 2
        if np.min(np.abs(ref[:, 0] - middle)) <= 0.5:
            return None
        radius = math.sqrt((pen * h / 2) ** 2 + 1 / 6)

        def score(points: np.ndarray) -> int:
            hits, total = self._footprint(points, radius)
            return 2 * hits - total

        result = []
        gain = 0
        for side, path in ((True, left), (False, right)):
            pts = xy[(xy[:, 0] < middle) == side]
            ink = ref[(ref[:, 0] < middle) == side]
            if min(len(pts), len(ink)) < 12:
                return None
            low, high = pts.min(0), pts.max(0)
            top = ink.min(0) + (pen * h - 1) / 2
            bottom = ink.max(0) - (pen * h - 1) / 2
            limit = min(0.16 * h, 6)
            if (
                np.max(np.abs(low - top)) > limit
                or np.max(np.abs(high - bottom)) > limit
                or high[1] - low[1] < (0.35 - pen) * h
            ):
                return None
            ratio = (bottom[1] - top[1]) / (high[1] - low[1])
            if not 0.8 < ratio < 1.2:
                return None
            new = pts.copy()
            new[:, 1] = (pts[:, 1] - low[1]) * ratio + top[1]
            change = score(new) - score(pts)
            if (
                change >= max(3, 0.025 * len(pts))
                and np.mean(self._lookup(new) <= 0.6) >= 0.85
            ):
                gain += change
                dy = (cy - top[1] + (low[1] - origin[1]) * ratio) / h
                result.append((path, float(dy), float(cap * ratio)))
            else:
                result.append((path, y, cap))
        return result if gain > max(8, 0.1 * len(xy)) else None

    def cells(
        self,
        t: Text,
        glyphs: list[Glyph],
        anchor: float,
        x: float,
        y: float,
        advances: list[float],
        height: float,
        pen: float,
    ) -> list[_Cell] | None:
        """Keep fitted character bodies separate from the run's advances."""
        if not self.remaining or not 1 <= len(glyphs) <= 20:
            return None
        run = self._place(t, glyphs, anchor, x, y, advances, height, pen)
        changed = run is not None
        if run:
            x, y, advances, height, pen = run
        # A BIGFONT syllable can have ascenders or lower components well
        # outside the nominal cap. On large uncompressed labels, allow a
        # small correction inside each cell without moving its neighbours.
        # A heading made of widely spaced single characters can accumulate
        # drift at the far end. The blank cells allow a larger correction.
        pixels = t.height * self.fit.grid.zoom
        words = t.text.split()
        spaced = (
            "  " in t.text
            and len(words) >= 2
            and all(len(word) == 1 for word in words)
            and pixels >= 9
        )
        individual = len(glyphs) > 1 and (
            spaced or (pixels >= 20 and t.width_factor == 1)
        )
        result = []
        for char, glyph, w in zip(t.text, glyphs, advances):
            cell = (x, y, w, height, pen)
            if individual and glyph.path and self.remaining:
                fit = self._place(t, [glyph], 0.5, x, y, [w], height, pen)
                if fit:
                    u, v, widths, h, weight = fit
                    # The curved strokes of parentheses can occupy about
                    # two thirds of a cell. Keep the original advance.
                    minimum = 0.65 if char in "()" else 0.78
                    if (
                        minimum < widths[0] / w < 1.22
                        and abs(u - x + (widths[0] - w) / 2)
                        < (0.35 if spaced else 0.15)
                        and abs(v - y + (h - height) / 2) < 0.13
                    ):
                        cell = (u, v, widths[0], h, weight)
                        changed = True
            result.append(cell)
            x += w
        if changed and len(glyphs) == 1:
            result[0] = self._refine_cell(t, glyphs[0], result[0], pixels)
        return result if changed else None

    def _place(
        self,
        t: Text,
        glyphs: list[Glyph],
        anchor: float,
        x: float,
        y: float,
        advances: list[float],
        height: float,
        pen: float,
    ) -> tuple[float, float, list[float], float, float] | None:
        """Choose one bounded adjustment in the label's local cap frame."""
        h = t.height * self.fit.grid.zoom
        if (
            not self.remaining
            or not 7 <= h <= 140
            or not all(math.isfinite(w) and 0 < w <= 8 for w in advances)
            or not all(math.isfinite(v) for v in (t.rotation, x, y))
            or t.mirrored
            or t.slant
            or any(g.path and not g.samples for g in glyphs)
        ):
            return None
        self.remaining -= 1
        traces = []
        left = x
        for glyph, width in zip(glyphs, advances):
            if glyph.samples:
                traces.append(
                    np.array(glyph.samples) * (width / glyph.advance, height)
                    + (left, y)
                )
            left += width
        if not traces:
            return None
        run = np.concatenate(traces)
        center = self.fit.device(t.insert)
        if not all(map(math.isfinite, center)) or not np.isfinite(run).all():
            return None
        c, s = math.cos(t.rotation), math.sin(t.rotation)
        frame = np.array(((c, -s), (-s, -c))) * h
        points = run[np.linspace(0, len(run) - 1, min(100, len(run))).astype(int)]
        original = points @ frame + center
        size = (self.fit.grid.cols, self.fit.grid.rows)
        if np.mean(np.all((original >= 0) & (original < size), axis=1)) < 0.7:
            return None

        def cost(distances: np.ndarray) -> np.ndarray:
            # Cap the effect of clipped ends and differences in typeface.
            d = np.clip(distances / max(1.4, 0.05 * h), -1.5, 2.2)
            return (d + 0.3 * np.clip(d, -0.5, 2) ** 2).mean(axis=-1)

        before = cost(self._lookup(original))
        if before < -0.75:
            return None
        midpoint = np.array(((x + left) / 2, y + height / 2))

        def choose(options):
            params = np.array(options)
            xy = points * params[:, None, :2] + params[:, None, 2:]
            distances = self._lookup(xy @ frame + center)
            # Prefer the declared position and proportions on a tie.
            delta = params[:, :2] - 1
            shift = params[:, 2:] + midpoint * delta
            penalty = np.abs(delta) @ (0.09, 0.16) + np.abs(shift).sum(axis=1) * 0.07
            scores = cost(distances)
            j = np.argmin(scores + penalty)
            return scores[j], params[j], distances[j]

        width = left - x
        pivot = x + anchor * width
        stride = max(0.045, 1 / h)
        minimum = 0.65 if t.text.isascii() else 0.83
        options = [
            (scale, 1, pivot * (1 - scale) + dx, dy)
            for scale in (2 / 3, 0.8, 0.9, 1, 1.1, 1.2, 4 / 3, 1.5)
            if scale >= minimum
            for dx in (0, -0.09, 0.09, -0.18, 0.18)
            for dy in (0, -stride, stride)
        ]
        # Compressed cells may have been anchored before scaling, or
        # expanded by the authoring tool around the start of the run.
        if 0.6 <= t.width_factor < 1:
            k = 1 / t.width_factor
            options.extend(
                ((1, 1, -anchor * width * (k - 1), 0), (k, 1, x * (1 - k), 0))
            )
        score, params, support = choose(options)
        for step in (1, 0.5, 0.25):
            sx, sy, u, v = params
            dw = min(0.12, max(0.018, 0.15 / width)) * step
            dh = 0.07 * step
            move = min(0.09, stride) * step
            options = [
                (sx + a, sy + b, u - midpoint[0] * a + dx, v - midpoint[1] * b + dy)
                for a, b, dx, dy in product(
                    (-dw, 0, dw), (-dh, 0, dh), (-move, 0, move), (-move, 0, move)
                )
                if minimum <= sx + a <= 1.7 and 0.74 < height * (sy + b) < 1.08
            ]
            if options:
                score, params, support = choose(options)
        if (
            score > 0.45
            or before - score < 0.12
            or np.mean(support <= 1.8) < 0.75
            # Do not attract strokes into the interior of a solid fill.
            or np.mean(support < -max(2, pen * h)) > 0.35
        ):
            return None
        sx, sy, u, v = map(float, params)
        if before < -0.25 and abs(u + (sx - 1) * midpoint[0]) > 0.08:
            return None
        # Retain the original weight unless the sample strongly indicates
        # a one-pixel drafting pen on an otherwise large label.
        new_pen = (
            1 / h if pen * h >= 3.5 and np.percentile(support, 10) > -0.85 else pen
        )
        if len(run) > 512:
            run = run[np.linspace(0, len(run) - 1, 512).astype(int)]
        fitted = (run * (sx, sy) + (u, v)) @ frame + center
        before_ink, _ = self._footprint(run @ frame + center, pen * h * 0.5 + 1.25)
        after_ink, _ = self._footprint(fitted, new_pen * h * 0.5 + 1.25)
        if after_ink < 0.99 * before_ink:
            return None
        return x * sx + u, y * sy + v, [w * sx for w in advances], height * sy, new_pen
