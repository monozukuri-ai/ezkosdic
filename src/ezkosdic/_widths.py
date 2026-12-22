"""Projection of polyline widths perpendicular to their original edges."""

from __future__ import annotations

import math

from .drawing import XY, Affine, Drawing, DrawingEntity

IDENTITY: Affine = (1, 0, 0, 1, 0, 0)


def width_frame(
    drawing: Drawing, item: DrawingEntity, sheet_scale: float = 1.0
) -> Affine:
    source = item.source
    if source.parent_placement is not None:
        return drawing.placements[source.parent_placement].transform
    if drawing.space == "paper":
        if source.view_index is not None:
            return drawing.views[source.view_index].model_to_paper or IDENTITY
        return (sheet_scale, 0, 0, sheet_scale, 0, 0)
    return IDENTITY


def uniform_scale(frame: Affine) -> float | None:
    """A single width scale exists for similarities, including reflections."""
    a, b, c, d, _, _ = frame
    length = math.hypot(a, b)
    if (
        math.isclose(length, math.hypot(c, d))
        and abs(a * c + b * d) <= 1e-10 * length**2
    ):
        return length
    return None


def normal(p: XY, q: XY, frame: Affine) -> XY:
    # Recover the original tangent up to sign. Transform its unit normal
    # back into the output space to find the direction of both end faces.
    a, b, c, d, _, _ = frame
    dx, dy = q[0] - p[0], q[1] - p[1]
    u, v = d * dx - c * dy, a * dy - b * dx
    norm = math.hypot(u, v)
    if not norm:
        return (0.0, 0.0)
    return (c * u - a * v) / norm, (d * u - b * v) / norm
