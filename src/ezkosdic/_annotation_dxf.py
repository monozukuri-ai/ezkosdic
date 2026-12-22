"""Optional native DXF annotations with the supplied KOSDIC graphics."""

from __future__ import annotations

import json
import math
from collections import defaultdict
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


def _leader(space: Any, rows: list[tuple[Row, Any]], group: Row) -> bool:
    emitted = False
    for row, entity in rows:
        if row["source"]["metadata"].get("role") != "leader_line":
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
    dimension = space.new_entity(
        "DIMENSION", dxfattribs={**_props(rows[0][1]), **attrs}
    )
    _source(dimension, group)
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
