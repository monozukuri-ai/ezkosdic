"""Editable DXF widths on linear, circular and affinely placed edges."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from ._ir_geometry import wide_polyline
from ._widths import IDENTITY
from .drawing import Arc

Row = dict[str, Any]


def set_widths(entity: Any, row: dict[str, Any]) -> None:
    """Restore DXF vertex groups 40 and 41 without losing group 42."""
    widths = row["metadata"]["kosdic"]["segment_widths"]
    vertices = row["vertices"]
    if len(entity) != len(vertices) or len(widths) != len(vertices) - int(
        not row["closed"]
    ):
        raise ValueError("Polyline width count does not match the exported edges")
    points = []
    for i, vertex in enumerate(vertices):
        start, end = widths[i] if i < len(widths) else (0, 0)
        if not (math.isfinite(start) and math.isfinite(end) and min(start, end) >= 0):
            raise ValueError("Expected finite non-negative polyline widths")
        bulge = vertex[2] if len(vertex) == 3 else 0.0
        points.append((vertex[0], vertex[1], start, end, bulge))
    entity.dxf.discard("const_width")
    entity.dxf.lineweight = 0
    entity.set_points(points, format="xyseb")


def _local_polyline(row: Row) -> tuple[Row, list[float], Row]:
    """Express the original pen and bulge in unscaled block coordinates."""
    frame = row["metadata"]["kosdic"]["width_insert"]
    attrs = {key: frame[key] for key in ("xscale", "yscale", "rotation")}
    sx, sy = attrs["xscale"], attrs["yscale"]
    if min(sx, sy) <= 0 or not all(map(math.isfinite, attrs.values())):
        raise ValueError("Invalid wide polyline insertion")
    widths = row["source"]["metadata"]["segment_widths"]
    if row["kind"] == "ELLIPSE":
        if len(widths) != 1 or not math.isclose(sy / sx, row["ratio"]):
            raise ValueError("Inconsistent elliptical polyline placement")
        start, end = row["start_param"], row["end_param"]
        if abs(end - start) == math.tau:
            start, sweep = frame["start"], frame["sweep"]
            if not math.isfinite(start) or abs(sweep) != math.tau:
                raise ValueError("Invalid polyline seam")
        else:
            sign = 1 if row["ccw"] else -1
            sweep = sign * ((sign * (end - start)) % math.tau)
        radius = math.hypot(*row["major_axis"]) / sx
        arc = Arc((0, 0), radius, start, sweep)
        return wide_polyline(arc, widths, IDENTITY, set()), row["center"], attrs
    # Fold the orthogonal factor of the insertion (including a possible
    # reflection) into the local vertices. Only the two scales and the
    # rotation of the principal axes remain on the block reference.
    angle = math.radians(attrs["rotation"])
    c, s = math.cos(angle), math.sin(angle)
    origin = row["vertices"][0]
    vertices = []
    for x, y in row["vertices"]:
        x, y = x - origin[0], y - origin[1]
        vertices.append([(c * x + s * y) / sx, (c * y - s * x) / sy])
    return (
        {
            "vertices": vertices,
            "closed": row["closed"],
            "metadata": {"kosdic": {"segment_widths": widths}},
        },
        origin,
        attrs,
    )


def restore_width_blocks(doc: Any, items: list[tuple[Row, Any]]) -> None:
    """Replace only projections that a world-space LWPOLYLINE cannot retain."""
    by_owner: dict[str, list[tuple[Row, Any]]] = defaultdict(list)
    for row, entity in items:
        by_owner[entity.dxf.owner].append((row, entity))
    for members in by_owner.values():
        space = members[0][1].get_layout()
        order = [(e.dxf.handle, e) for e in space]
        replacements = {}
        for row, entity in members:
            local, origin, attrs = _local_polyline(row)
            block = doc.blocks.new_anonymous_block()
            curve = block.add_lwpolyline(
                local["vertices"],
                format="xyb",
                close=local["closed"],
                dxfattribs=entity.graphic_properties(),
            )
            set_widths(curve, local)
            attrs.update(layer=entity.dxf.layer, invisible=entity.dxf.invisible)
            replacements[entity.dxf.handle] = space.add_blockref(
                block.name, origin, dxfattribs=attrs
            )
            space.delete_entity(entity)
        space.entity_space.clear()
        space.entity_space.extend(replacements.get(key, e) for key, e in order)
