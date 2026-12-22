"""Optional native DXF annotations with the supplied KOSDIC graphics."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from functools import partial
from typing import Any

from .document import Diagnostic

Row = dict[str, Any]
_APP = "EZKOSDIC"


def _props(entity: Any) -> Row:
    attrs = entity.dxfattribs()
    return {
        key: attrs[key]
        for key in ("layer", "color", "linetype", "lineweight", "true_color")
        if key in attrs
    }


def _source(entity: Any, group: Row) -> None:
    # Preserve the declared quantity even when DXF recomputes a different
    # geometric measurement or the displayed string overrides both values.
    tags: list[tuple[int, Any]] = [
        (1000, group["kind"]),
        (1000, str(group["source"]["entity_id"])),
    ]
    for m in group["measurements"][:16]:
        value = {k: m[k] for k in ("id", "value", "unit_id", "lower", "upper")}
        tags.append((1000, json.dumps(value, separators=(",", ":"))))
    entity.set_xdata(_APP, tags)


def mask_terminators(outlines: list[Any]) -> None:
    """Place a DXF WIPEOUT just behind each opaque terminator boundary."""
    groups: dict[str, list[Any]] = defaultdict(list)
    for edge in outlines:
        groups[edge.dxf.owner].append(edge)
    for members in groups.values():
        space = members[0].get_layout()
        original = list(space)
        masks: dict[str, list[Any]] = defaultdict(list)
        for edge in members:
            # WIPEOUT supports only straight edges. Keep the exact conic
            # for the outline and approximate just its interior mask.
            if edge.dxftype() == "HATCH":
                # A partially clipped marker has separate open strokes.
                # Its background may consist of several disjoint polygons.
                rings = [[v[:2] for v in p.vertices] for p in edge.paths]
            elif edge.dxftype() == "LWPOLYLINE":
                rings = [edge.get_points("xy")]
            else:
                turn = 360.0 if edge.dxftype() == "CIRCLE" else math.tau
                rings = [list(edge.vertices(turn * i / 96 for i in range(96)))]
            for points in rings:
                if len({p[0] for p in points}) < 2 or len({p[1] for p in points}) < 2:
                    continue
                mask = space.add_wipeout(points)
                mask.dxf.layer = edge.dxf.layer
                mask.dxf.invisible = edge.dxf.invisible
                masks[edge.dxf.handle].append(mask)
        # Reorder only this entity space. Ownership and handles stay intact.
        ordered = []
        for entity in original:
            if additions := masks.get(entity.dxf.handle):
                ordered.extend(additions)
                if entity.dxftype() == "HATCH":
                    space.delete_entity(entity)
                    continue
            ordered.append(entity)
        space.entity_space.clear()
        space.entity_space.extend(ordered)


def _leader(space: Any, rows: list[tuple[Row, Any]], group: Row) -> bool:
    emitted = False
    for row, entity in rows:
        if row["source"]["metadata"].get("role") != "leader_line":
            continue
        if row.get("metadata", {}).get("kosdic", {}).get("segment_widths"):
            # A LEADER cannot carry a taper or bulged polyline segment.
            continue
        if row["kind"] == "LWPOLYLINE" and not row["closed"]:
            points = row["vertices"]
        elif row["kind"] == "LINE":
            points = [row["p1"], row["p2"]]
        else:
            continue
        # The arrow has its own frame, style and shape in KOSDIC. Never
        # superimpose an automatically generated DXF arrow or hook line.
        leader = space.new_entity(
            "LEADER",
            dxfattribs={
                **_props(entity),
                "has_arrowhead": 0,
                "annotation_type": 3,
                "has_hookline": 0,
                "path_type": 0,
                "dimstyle": "Standard",
            },
        )
        leader.set_vertices(points)
        # LEADER strokes use the dimension style even when the entity
        # has an explicit lineweight. Keep each occurrence independent.
        override = leader.override()
        override.set_dimline_format(
            color=leader.dxf.color,
            linetype=leader.dxf.linetype,
            lineweight=leader.dxf.lineweight,
        )
        override.commit()
        _source(leader, group)
        # Preserve draw order, especially when the leader runs under a
        # blanked terminator. new_entity appends the leader to the space.
        records = space.entity_space
        at = records.entities.index(entity)
        records.remove(leader)
        records.insert(at, leader)
        space.delete_entity(entity)
        emitted = True
    return emitted


def _dimension_data(group: Row, parts: dict[str, list[Row]]) -> Row | None:
    curves = parts.get("dimension_line", [])
    if not curves:
        return None
    kind = group["kind"]
    measure: Row = next(iter(group["measurements"]), {})
    refs = measure.get("reference_points", ())
    if kind == "angular" and len(curves) == 1 and curves[0]["kind"] == "ARC":
        arc = curves[0]
        center = arc["center"]
        start, end = arc["start_angle"], arc["end_angle"]
        if not arc["ccw"]:
            start, end = end, start

        def at(t: float) -> tuple[float, float]:
            u = math.radians(t)
            return center[0] + arc["radius"] * math.cos(u), center[1] + arc[
                "radius"
            ] * math.sin(u)

        return {
            "dimtype": 5,
            "defpoint": at(start + ((end - start) % 360.0) / 2.0),
            "defpoint2": at(start),
            "defpoint3": at(end),
            "defpoint4": center,
        }
    if kind in ("radius", "diameter") and len(refs) == 2:
        return {
            "dimtype": 4 if kind == "radius" else 3,
            "defpoint": refs[0],
            "defpoint4": refs[1],
            "leader_length": 0.0,
        }
    if kind != "linear" or not all(r["kind"] == "LINE" for r in curves):
        return None
    if len(refs) != 2:
        refs = [r["p1"] for r in parts.get("extension_line", []) if r["kind"] == "LINE"]
    if len(refs) != 2:
        return None
    a, b = curves[0]["p1"], curves[-1]["p2"]
    dx, dy = measure.get("direction") or (b[0] - a[0], b[1] - a[1])
    if (not dx and not dy) or refs[0] == refs[1]:
        return None
    angle = math.degrees(math.atan2(dy, dx)) % 360.0
    return {
        "dimtype": 0,
        "defpoint": a,
        "defpoint2": refs[0],
        "defpoint3": refs[1],
        "angle": angle,
    }


def _common(values: list[float]) -> float | None:
    if values and all(math.isclose(v, values[0], abs_tol=1e-12) for v in values):
        return values[0]
    return None


def _extension_style(attrs: Row, lines: list[Row]) -> Row:
    """Recover editable linear dimension offsets only for aligned pairs."""
    if attrs["dimtype"] & 15 or len(lines) != 2:
        return {}
    angle = math.radians(attrs["angle"])
    c, s = math.cos(angle), math.sin(angle)
    refs = [attrs["defpoint2"], attrs["defpoint3"]]
    offsets, overshoots = [], []

    def along(p: list[float], q: list[float]) -> float:
        return abs(c * (p[0] - q[0]) + s * (p[1] - q[1]))

    for line in lines:
        if line["kind"] != "LINE":
            return {}
        p, q = line["p1"], line["p2"]

        ref = min(refs, key=partial(along, p))
        refs.remove(ref)
        target = attrs["defpoint"]
        height = c * (target[1] - ref[1]) - s * (target[0] - ref[0])
        eps = 1e-9 * max(abs(height), math.dist(p, q))
        if abs(height) <= eps or along(p, ref) > eps or along(p, q) > eps:
            return {}
        sign = math.copysign(1.0, height)
        a, b = sorted(
            sign * (c * (pt[1] - ref[1]) - s * (pt[0] - ref[0])) for pt in (p, q)
        )
        if a < -eps or a > abs(height) + eps or b < abs(height) - eps:
            return {}
        offsets.append(max(0.0, a))
        overshoots.append(max(0.0, b - abs(height)))
    return {
        key: v
        for key, pair in (("dimexo", offsets), ("dimexe", overshoots))
        if (v := _common(pair)) is not None
    }


def _dimension_style(
    attrs: Row, group: Row, parts: dict[str, list[Row]], label: Row | None
) -> Row:
    style = _extension_style(attrs, parts.get("extension_line", []))
    if label:
        style["dimtxt"] = label["height"]
        # The anonymous block holds the displayed text. CAD applications
        # regenerating that block use the dimension's own text style.
        style["dimtxsty"] = label["style"]
    # Predefined KOSDIC arrowheads extend 7.5 units along the symbol's
    # local x axis. The transform already includes camera or block scale.
    arrows = [p for p in group["parts"] if p["role"] == "terminator" and p["enabled"]]
    sizes = []
    for part in arrows:
        if (
            part["symbol"]
            not in {"filled arrow", "unfilled arrow", "blanked arrow", "open arrow"}
            or not part["transform"]
        ):
            break
        sizes.append(7.5 * math.hypot(*part["transform"][:2]))
    else:
        size = _common(sizes)
        if size and math.isfinite(size):
            style["dimasz"] = size
    return style


def dimension_defaults(doc: Any) -> None:
    """Support readers which regenerate all dimensions from the DXF header."""
    styles = [d.override().dimstyle_attribs for d in doc.query("DIMENSION")]
    names = {s.get("dimtxsty") for s in styles}
    if len(names) == 1 and None not in names:
        doc.dimstyles.get("Standard").dxf.dimtxsty = names.pop()
    for key in ("dimasz", "dimtxt", "dimexo", "dimexe"):
        if styles and all(key in s for s in styles):
            value = _common([s[key] for s in styles])
            if value is not None:
                doc.header["$" + key.upper()] = value


def _dimension(space: Any, rows: list[tuple[Row, Any]], group: Row) -> bool:
    parts: dict[str, list[Row]] = defaultdict(list)
    for row, _ in rows:
        parts[row["source"]["metadata"]["role"]].append(row)
    attrs = _dimension_data(group, parts)
    if not attrs:
        return False
    doc = space.doc
    block = doc.blocks.new_anonymous_block("D")
    attrs["geometry"] = block.name
    attrs["dimtype"] |= 32
    attrs["dimstyle"] = "Standard"
    labels = [p for p in parts["text"] if p["kind"] == "TEXT"]
    values = {
        p["id"]
        for p in group["parts"]
        if (p.get("text_role") or "").casefold()
        in {"dimension value", "dimension text"}
    }
    text = next(
        (p for p in labels if p["source"]["metadata"]["item_id"] in values),
        labels[0] if labels else None,
    )
    if text:
        attrs.update(
            text=text["text"],
            text_midpoint=text["insert"],
            text_rotation=text["rotation"],
        )
        attrs["dimtype"] |= 128
    else:
        attrs.update(text=" ", text_midpoint=attrs["defpoint"])
    # Retain the original strokes, label, tolerance text, terminators and
    # fills in an anonymous graphics block without a DIMSTYLE regeneration.
    # The first stroke may be a separately frozen extension line.
    # Keep the callout on its own layer and each stroke on its own layer.
    props = _props(rows[0][1])
    if "layer" in group:
        props["layer"] = group["layer"]
    dimension = space.new_entity("DIMENSION", dxfattribs={**props, **attrs})
    _source(dimension, group)
    overrides = _dimension_style(attrs, group, parts, text)
    if overrides:
        style = dimension.override()
        style.update(overrides)
        style.commit()
    for _, entity in rows:
        space.move_to_layout(entity, block)
    return True


def convert(
    doc: Any, sections: list[tuple[Any, list[Row], list[Any]]], groups: list[Row]
) -> list[Diagnostic]:
    """Replace only fully identified occurrences, keeping unknowns visible."""
    if not groups:
        return []
    if _APP not in doc.appids:
        doc.appids.add(_APP)
    if "Standard" not in doc.dimstyles:
        doc.dimstyles.new("Standard")
    issues = []
    # Local block definitions can be reused. The same callout id in
    # expanded model or paper space is disambiguated by occurrence order.
    lookup = {}
    for g in groups:
        source = g["source"]
        lookup[(source["entity_id"], source["order"])] = g
        lookup.setdefault((source["entity_id"], None), g)
    for space, rows, entities in sections:
        if len(rows) != len(entities):
            raise ValueError("Cannot associate DXF annotations after entity expansion")
        parts: dict[tuple[int, int | None], list[tuple[Row, Any]]] = defaultdict(list)
        for row, e in zip(rows, entities):
            meta = row.get("source", {}).get("metadata", {})
            if meta.get("callout_id") is not None:
                parts[(meta["callout_id"], meta.get("callout_order"))].append((row, e))
        for key, members in parts.items():
            group = lookup.get(key)
            if not group:
                continue
            roles = {row["source"]["metadata"]["role"] for row, _ in members}
            if "leader_line" in roles:
                converted = _leader(space, members, group)
            elif "dimension_line" in roles:
                converted = _dimension(space, members, group)
            else:
                continue
            if not converted:
                issues.append(
                    Diagnostic(
                        "native-annotation-fallback",
                        "Insufficient data for an editable DXF annotation. Original graphics retained",
                        key[0],
                    )
                )
    return issues
