"""Map one or more drawing sheets to CAD 2D IR paper layouts."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import asdict, replace
from itertools import chain
from typing import Any

from ._ir_geometry import _boundary, geometry_fields
from .document import Diagnostic, Document, StrokeMode
from .drawing import (
    XY,
    Arc,
    Circle,
    Drawing,
    Ellipse,
    Line,
    Polyline,
    Segment,
    Sheet,
    View,
)
from .export import IRResult, Statistics, _Exporter, _name, _view_meta

_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "km": 1e6, "um": 0.001}


def _sheet(
    sheet: Sheet, index: int, used: set[str], issues: list[Diagnostic]
) -> dict[str, Any]:
    base = _name(sheet.name or sheet.number or "", f"Sheet {index}")
    name = base
    n = 1
    while name.casefold() in used:
        n += 1
        name = f"{base} ({n})"
    used.add(name.casefold())
    page: dict[str, Any] = {
        "name": name,
        "entities": [],
        "viewports": [],
        "active": index == 1,
        "tab_order": index,
        "metadata": {"kosdic": {"sheet": asdict(sheet), "views": []}},
    }
    if sheet.unit not in _MM:
        issues.append(
            Diagnostic(
                "unknown-paper-unit",
                "Sheet units unavailable. Coordinates retained without rescaling",
                sheet.id,
            )
        )
    elif sheet.size is None or min(sheet.size) <= 0:
        issues.append(
            Diagnostic(
                "missing-paper-size",
                "Missing or non-positive paper size. IR plot size omitted",
                sheet.id,
            )
        )
    else:
        page["paper"] = {
            "units": "mm",
            "size_mm": [s * _MM[sheet.unit] for s in sheet.size],
            "margins_mm": [0.0, 0.0, 0.0, 0.0],
            "rotation": 0,
        }
    return page


def _extrema(path: tuple[Segment, ...]) -> Iterator[XY]:
    """Bound a shape-only viewport even when it lies outside the image box."""
    for edge in path:
        curve = edge.geometry
        if isinstance(curve, Line):
            yield curve.start
            yield curve.end
        elif isinstance(curve, Polyline):
            yield from curve.points
        elif isinstance(curve, Arc):
            x, y = curve.center
            sign = math.copysign(1, curve.sweep)
            angles = [curve.start_angle, curve.end_angle]
            for i in range(4):
                a = i * math.pi / 2
                if (sign * (a - curve.start_angle)) % math.tau <= abs(curve.sweep):
                    angles.append(a)
            for a in angles:
                yield x + curve.radius * math.cos(a), y + curve.radius * math.sin(a)
        elif isinstance(curve, (Circle, Ellipse)):
            x, y = curve.center
            if isinstance(curve, Circle):
                dx = dy = curve.radius
            else:
                # The native pass has already tessellated partial ellipses.
                dx = math.hypot(curve.axis_x[0], curve.axis_y[0])
                dy = math.hypot(curve.axis_x[1], curve.axis_y[1])
            yield x - dx, y - dy
            yield x + dx, y + dy
        else:
            yield from curve.control_points


def _window(
    view: View, index: int, clip: bool, issues: list[Diagnostic]
) -> dict[str, Any] | None:
    # Only similarities can be represented by VIEWPORT height and twist.
    if (
        not clip
        or not view.model_to_paper
        or not view.window
        or (not view.window_clip and not view.boundary)
    ):
        return None
    a, b, c, d, x, y = view.model_to_paper
    scale = math.hypot(a, b)
    if not scale or math.hypot(a - d, b + c) > 1e-10 * scale:
        return None
    if view.aperture is not None and len(view.aperture) != 1:
        return None
    points = (
        tuple(_extrema(view.aperture[0]))
        if not view.window_clip and view.aperture
        else view.window
    )
    if not points:
        return None
    xmin = min(p[0] for p in points)
    xmax = max(p[0] for p in points)
    ymin = min(p[1] for p in points)
    ymax = max(p[1] for p in points)
    width, height = xmax - xmin, ymax - ymin
    if min(width, height) <= 0:
        return None
    cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
    dx, dy = cx - x, cy - y
    vc = [(a * dx + b * dy) / (scale * scale), (-b * dx + a * dy) / (scale * scale)]
    meta: dict[str, Any] = {
        "index": index,
        "image_id": view.image_id,
        "mapping_id": view.mapping_id,
        "model_id": view.model_id,
        "model_to_paper": list(view.model_to_paper),
    }
    if view.aperture:
        path = view.aperture[0]
        if not path:
            return None
        first = path[0].geometry
        if len(path) == 1 and (
            isinstance(first, Circle)
            or (isinstance(first, Ellipse) and abs(first.sweep) == math.tau)
        ):
            meta["clip"] = geometry_fields(first, set())
        else:
            notes: set[str] = set()
            vertices = [
                v for segment in path for v in _boundary(segment.geometry, notes)
            ]
            if len(vertices) < 3:
                return None
            if notes:
                issues.append(
                    Diagnostic(
                        "sampled-clip",
                        "Curved viewport mask tessellated for DXF",
                        view.clip_id,
                    )
                )
            meta["clip"] = {"kind": "LWPOLYLINE", "vertices": vertices, "closed": True}
    elif any(
        min(abs(px - xmin), abs(px - xmax)) > 1e-10 * width
        or min(abs(py - ymin), abs(py - ymax)) > 1e-10 * height
        for px, py in points
    ):
        meta["clip"] = {
            "kind": "LWPOLYLINE",
            "vertices": [list(p) for p in points],
            "closed": True,
        }
    return {
        "id": f"v{index + 1}",
        "center": [cx, cy],
        "width": width,
        "height": height,
        "view_center": vc,
        "view_height": height / scale,
        "rotation": math.degrees(math.atan2(b, a)),
        "visible": view.visible,
        "metadata": {"kosdic": meta},
        "source": {
            "format": "unknown",
            "id": str(view.id),
            "kind": "PRESENTATION_VIEW",
        },
    }


def _viewports(
    view: View, index: int, clip: bool, issues: list[Diagnostic], remaining: int
) -> list[dict[str, Any]]:
    """Preserve a split mask as separate windows on one shared model."""
    paths = view.aperture
    if remaining <= 0:
        return []
    if not paths or len(paths) == 1:
        single = _window(view, index, clip, issues)
        return [single] if single else []
    if len(paths) > remaining:
        return []
    windows: list[dict[str, Any]] = []
    boxes: list[tuple[float, float, float, float]] = []
    for j, path in enumerate(paths, 1):
        # Each path is already intersected with the active window.
        part = replace(view, window_clip=False, aperture=(path,))
        window = _window(part, index, clip, issues)
        if window is None:
            return []
        x, y = window["center"]
        w, h = window["width"] / 2, window["height"] / 2
        # Disjoint bounding boxes guarantee there are no nested holes.
        # Ambiguous overlaps fall back to paper geometry.
        if any(
            x + w > left and x - w < right and y + h > bottom and y - h < top
            for left, bottom, right, top in boxes
        ):
            return []
        boxes.append((x - w, y - h, x + w, y + h))
        window["id"] += f"p{j}"
        window["metadata"]["kosdic"]["component"] = j
        windows.append(window)
    return windows


def _unique_layer(tables: dict[str, Any], base: str) -> str:
    names = {x.casefold() for x in tables["layers"]}
    name = base
    i = 1
    while name.casefold() in names:
        i += 1
        name = f"{base}_{i}"
    tables["layers"][name] = {}
    return name


def _separate_models(
    ir: dict[str, Any], views: tuple[View, ...], models: dict[int, int]
) -> dict[int, str]:
    """Isolate independent model roots by freezing their INSERT layers."""
    if len(models) <= 1:
        return {}
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in ir["entities"]:
        idx = row["source"]["metadata"]["view_index"]
        grouped[views[idx].model_id].append(row)
    ir["entities"] = []
    layers = {}
    for i, (model, entities) in enumerate(grouped.items(), 1):
        name = f"KOSDIC_MODEL_{model}"
        layer = _unique_layer(ir["tables"], name)
        layers[model] = layer
        ir["tables"]["blocks"][name] = {
            "base_point": [0.0, 0.0],
            "entities": entities,
            "metadata": {"kosdic": {"model_id": model}},
        }
        ir["entities"].append(
            {
                "id": f"model{i}",
                "kind": "INSERT",
                "block": name,
                "insert": [0.0, 0.0],
                "transform": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                "layer": layer,
            }
        )
    return layers


def _inherit_freezes(writer: _Exporter) -> dict[str, frozenset[int]]:
    """Preserve per-view visibility when a parent no longer owns a DXF layer."""
    drawing = writer.drawing
    frozen = {l.name: frozenset(l.frozen_in) for l in drawing.layers if l.frozen_in}
    if not frozen or (writer.blocks and not drawing.callouts):
        return {}
    empty: frozenset[int] = frozenset()
    groups = {
        c.source.order: frozen.get(c.source.layer, empty) for c in drawing.callouts
    }
    parents: list[frozenset[int]] = []
    if not writer.blocks:
        # The placement stream is parent-first, including nested symbols.
        for placement in drawing.placements:
            s = placement.source
            views = frozen.get(s.layer, empty)
            if s.parent_placement is not None:
                views = views | parents[s.parent_placement]
            parents.append(views)

    variants: dict[tuple[str, frozenset[int]], str] = {}
    tables = writer.tables
    for s in chain(
        (group.source for group in drawing.callouts),
        (item.source for item in drawing.entities),
    ):
        inherited = (
            groups.get(s.callout_order, empty) if s.callout_order is not None else empty
        )
        if not writer.blocks and s.parent_placement is not None:
            inherited = inherited | parents[s.parent_placement]
        direct = frozen.get(s.layer, empty)
        if inherited <= direct:
            continue
        layer = writer.layer_name(s.layer)
        key = (layer, direct | inherited)
        if key not in variants:
            # Keep unconditionally visible siblings on the original layer.
            name = _unique_layer(tables, f"KOSDIC_{len(variants) + 1}_{layer}"[:200])
            tables["layers"][name] = {
                **tables["layers"].get(layer, {}),
                "metadata": {
                    "kosdic": {"source_layer": s.layer, "frozen_in": sorted(key[1])}
                },
            }
            variants[key] = name
        writer.layer_overrides[s] = variants[key]
    return {name: views for (_, views), name in variants.items()}


def build_layouts(
    doc: Document,
    drawing: Drawing,
    sheet_id: int | None,
    view_id: int | None,
    blocks: bool,
    clip: bool,
    clip_tolerance: float | None,
    stroke_mode: StrokeMode,
) -> IRResult:
    if not drawing.sheets:
        raise ValueError("Layout export requires a drawing sheet")
    issues: list[Diagnostic] = []
    used = {"model"}
    pages = {s.id: _sheet(s, i, used, issues) for i, s in enumerate(drawing.sheets, 1)}
    model_units = {m.id: m.unit for m in drawing.definitions}
    models: dict[int, int] = {}
    flat: set[int] = set()
    for i, v in enumerate(drawing.views):
        page = pages[v.sheet_id]
        meta = _view_meta(v)
        meta["index"] = i
        page["metadata"]["kosdic"]["views"].append(meta)
        if not v.visible:
            meta["mode"] = "hidden"
            continue
        same_unit = not models or model_units.get(v.model_id) == model_units.get(
            next(iter(models))
        )
        if same_unit:
            models.setdefault(v.model_id, i)
        if clip and v.aperture == ():
            meta["mode"] = "outside"
            continue
        # Leave room for the main paper-space viewport under MAXACTVP.
        remaining = 63 - len(page["viewports"])
        windows = _viewports(v, i, clip, issues, remaining) if same_unit else []
        if windows:
            meta["mode"] = "viewport"
            page["viewports"].extend(windows)
        else:
            meta["mode"] = "paper"
            flat.add(i)
            issues.append(
                Diagnostic(
                    "paper-view",
                    "Emitting paper geometry because of an unsupported mapping, mask or viewport limit",
                    v.image_id,
                )
            )

    selected = set(models.values())
    root = replace(
        drawing,
        views=tuple(drawing.views[i] for i in models.values()),
        entities=tuple(e for e in drawing.entities if e.source.view_index in selected),
        callouts=tuple(c for c in drawing.callouts if c.source.view_index in selected),
    )
    writer = _Exporter(root, blocks)
    inherited = _inherit_freezes(writer)
    result = writer.run(layout=True)
    writer.layer_overrides.clear()
    ir = result.document
    ir["source"]["metadata"]["space"] = "layout"
    ir["layouts"] = list(pages.values())
    clipped = 0
    outside = 0
    skipped = 0
    if flat or any(e.source.view_index is None for e in drawing.entities):
        # This pass applies all sheet origins and preserves the order of
        # sheet annotations relative to any flattened images.
        paper = Drawing._from_native(
            doc._native.drawing(
                sheet_id,
                view_id,
                False,
                False,
                True,
                clip,
                clip_tolerance,
                True,
                stroke_mode=stroke_mode,
            ),
            doc.info,
        )
        items = tuple(
            e
            for e in paper.entities
            if e.source.view_index is None or e.source.view_index in flat
        )
        writer.drawing = replace(paper, entities=items)
        writer.blocks = False
        writer.items(
            sheet_scales={s.id: _MM.get(s.unit or "", 1.0) for s in paper.sheets}
        )
        for j, entity in enumerate(writer.ordered(None), 1):
            entity["id"] = f"p{j}"
            pages[entity["source"]["metadata"]["sheet_id"]]["entities"].append(entity)
        for callout in paper.callouts:
            if callout.source.view_index is None or callout.source.view_index in flat:
                page = pages[callout.source.sheet_id]  # type: ignore[index]
                page["metadata"]["kosdic"].setdefault("callouts", []).append(
                    writer.callout(callout)
                )
        if flat:
            visible_ids = {e.entity_id for e in items}
            issues.extend(
                di
                for di in paper.diagnostics
                if di not in writer.issues
                and (di.code != "partial-text-clip" or di.entity_id in visible_ids)
            )
            skipped = max(0, paper.skipped_count - drawing.skipped_count)
        clipped = paper.clipped_count if len(flat) == len(drawing.views) else 0
        outside = paper.outside_count if len(flat) == len(drawing.views) else 0

    model_layers = _separate_models(ir, drawing.views, models)
    view_layer = (
        _unique_layer(ir["tables"], "KOSDIC_VIEWPORTS")
        if any(p["viewports"] for p in pages.values())
        else ""
    )
    for page in pages.values():
        for viewport in page["viewports"]:
            v = drawing.views[viewport["metadata"]["kosdic"]["index"]]
            viewport["layer"] = view_layer
            viewport["frozen_layers"] = [
                writer.layer_name(l.name) for l in drawing.layers if v.id in l.frozen_in
            ]
            viewport["frozen_layers"].extend(
                name for name, views in inherited.items() if v.id in views
            )
            viewport["frozen_layers"].extend(
                name for mid, name in model_layers.items() if mid != v.model_id
            )
    stats = Statistics(
        writer.converted,
        writer.approximated,
        writer.skipped + skipped,
        drawing.hidden_count,
        clipped,
        outside,
    )
    return IRResult(ir, tuple(writer.issues + issues), stats)
