"""The unrotated viewing rectangle saved in a KOSCAD !DP header."""

from __future__ import annotations

import math
from itertools import pairwise
from typing import TYPE_CHECKING

from .drawing import XY, Drawing, DrawingEntity, Fill, Polyline

if TYPE_CHECKING:
    from .document import Info


def r15_source(info: Info) -> bool:
    # The !DI source version can differ from the application writing the
    # exchange file. Use a convention only if the index is unambiguous.
    fields = {
        (f.key, f.value)
        for f in info.metadata
        if f.group == "!DRAWING_INDEX_INFORMATION"
        and f.record == "!DI"
        and f.key in ("도면작성소프트웨어명", "도면작성소프트웨어버전")
    }
    return fields == {
        ("도면작성소프트웨어명", "AutoCAD"),
        ("도면작성소프트웨어버전", "R15(2002)"),
    }


def _retraced_corners(item: DrawingEntity) -> tuple[XY, ...]:
    fill = item.geometry
    if not (
        isinstance(fill, Fill)
        and fill.solid
        and fill.closed
        and len(fill.loops) == 1
        and len(fill.loops[0]) == 1
    ):
        return ()
    ring = fill.loops[0][0].geometry
    if not isinstance(ring, Polyline) or not ring.closed or len(ring.points) != 5:
        return ()
    a, b, c, d, e = ring.points
    return (a, b, d) if a == c == e and len({a, b, d}) == 3 else ()


def preview_triangles(drawing: Drawing) -> dict[int, tuple[XY, ...]]:
    """Recognize paired A-B-A-C-A rings outlining a rectangle in KOSCAD 1.1.

    Both paths retrace every edge and have zero area as stored. Require a
    common diagonal and opposite right-angled corners. Keep the original
    records and geometry for regular drawing, SVG and CAD output.
    """
    result: dict[int, tuple[XY, ...]] = {}
    if drawing.info.version != "1.1":
        return result
    for i, (a, b) in enumerate(pairwise(drawing.entities)):
        if i in result or not (first := _retraced_corners(a)):
            continue
        second = _retraced_corners(b)
        if (
            not second
            or a.source.view_index != b.source.view_index
            or a.source.parent_placement != b.source.parent_placement
            or a.source.layer != b.source.layer
            or a.source.visible != b.source.visible
            or a.style.color != b.style.color
        ):
            continue
        common = set(first).intersection(second)
        if len(common) != 2:
            continue
        p, q = common
        (u,) = set(first) - common
        (v,) = set(second) - common
        # A rectangle has equal diagonals with the same midpoint.
        length = math.dist(p, q)
        if math.isclose(length, math.dist(u, v)) and all(
            abs((p[j] - u[j]) + (q[j] - v[j])) <= length * 1e-9 for j in (0, 1)
        ):
            result[i], result[i + 1] = first, second
    return result


def preview_box(drawing: Drawing, paper_height: float) -> tuple[float, ...]:
    """Return the model's preview window in top-down sheet coordinates."""
    if len(drawing.views) != 1:
        raise ValueError("A preview window requires one view")
    matrix = drawing.views[0].model_to_paper
    if matrix is None or matrix[:4] != (1.0, 0.0, 0.0, 1.0):
        raise ValueError("The preview window requires a translated, unscaled view")
    custom: dict[str, str] = {}
    fields: dict[str, str] = {}
    for field in drawing.info.metadata:
        if field.group != "!DRAWING_PREVIEW_INFORMATION" or field.record != "!DP":
            continue
        key = field.user_id or field.key
        values = custom if field.user_id else fields
        if key in values and values[key] != field.value:
            raise ValueError(f"Conflicting !DP fields for {key}")
        values[key] = field.value or ""

    def pair(key: str) -> XY:
        a, b = custom[key].split(",")
        return float(a), float(b)

    try:
        left, bottom = pair("도면뷰잉최소점")
        right, top = pair("도면뷰잉최대점")
        ox, oy = pair("View기준점")
        angle = float(custom["View회전값"])
        w, h = float(fields["도면가로크기"]), float(fields["도면세로크기"])
    except (ValueError, KeyError) as exc:
        raise ValueError("Incomplete or invalid KOSCAD !DP preview window") from exc
    if angle != 0:
        raise ValueError("Rotated !DP preview windows are unsupported")
    # KOSCAD writes the corners and extents independently to six decimals.
    if not all(
        math.isfinite(v)
        and v > 0
        and math.isclose(v, span, rel_tol=1e-8, abs_tol=1.5e-6)
        for v, span in ((w, right - left), (h, top - bottom))
    ):
        raise ValueError("Inconsistent !DP preview dimensions")
    # The saved minimum and maximum are relative to the view reference
    # point. Use the camera placement just once, then invert the y axis.
    left, right = left + ox + matrix[4], right + ox + matrix[4]
    bottom, top = bottom + oy + matrix[5], top + oy + matrix[5]
    box = (left, paper_height - top, right - left, top - bottom)
    if not all(map(math.isfinite, box)) or min(box[2:]) <= 0:
        raise ValueError("Invalid !DP preview window")
    return box
