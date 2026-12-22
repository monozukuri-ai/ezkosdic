"""Write LAYOUT objects, physical paper and clipped VIEWPORTs in ezkosdic."""

from __future__ import annotations

import io
import math
from collections import defaultdict
from typing import Any

from ._layouts import _MM
from ._width_dxf import restore_width_blocks, set_widths
from .document import Diagnostic
from .export import (
    DXFResult,
    IRResult,
    _cad2d_ir,
    _dxf_corrections,
    _full_ellipse_turns,
    _mask_terminator,
    _vertical_shx,
)


def _clip_entity(page: Any, shape: dict[str, Any], layer: str) -> Any:
    opts = {"layer": layer}
    if shape["kind"] == "CIRCLE":
        return page.add_circle(shape["center"], shape["radius"], dxfattribs=opts)
    if shape["kind"] == "ELLIPSE":
        return page.add_ellipse(
            shape["center"], shape["major_axis"], shape["ratio"], dxfattribs=opts
        )
    return page.add_lwpolyline(
        shape["vertices"], format="xyb", close=True, dxfattribs=opts
    )


def _viewport(doc: Any, page: Any, window: dict[str, Any], status: int) -> None:
    from ezdxf.lldxf import const

    layer = window["layer"]
    if layer not in doc.layers:
        doc.layers.add(layer)
    doc.layers.get(layer).dxf.plot = 0
    x, y = window["view_center"]
    degrees = window["rotation"]
    angle = math.radians(degrees)
    # DXF stores group 12 in display coordinates, after the view twist.
    center = (
        x * math.cos(angle) - y * math.sin(angle),
        x * math.sin(angle) + y * math.cos(angle),
    )
    viewport = page.add_viewport(
        center=window["center"],
        size=(window["width"], window["height"]),
        view_center_point=center,
        view_height=window["view_height"],
        status=status,
        dxfattribs={
            "layer": layer,
            "view_twist_angle": degrees,
            "flags": const.VSF_LOCK_ZOOM,
        },
    )
    viewport.frozen_layers = window["frozen_layers"]
    shape = window["metadata"]["kosdic"].get("clip")
    if shape:
        clip = _clip_entity(page, shape, layer)
        viewport.dxf.clipping_boundary_handle = clip.dxf.handle
        viewport.dxf.flags |= const.VSF_NON_RECTANGULAR_CLIPPING
        clip.append_reactor_handle(viewport.dxf.handle)


def _default_page(sheet_id: int) -> Diagnostic:
    return Diagnostic(
        "default-dxf-paper",
        "No source plot size. DXF retains the writer's default page settings",
        sheet_id,
    )


def _flat_paper(doc: Any, sheet: dict[str, Any], diagnostics: list[Diagnostic]) -> None:
    """Keep the drawing in model space and set the physical print size."""
    size = sheet.get("size")
    factor = _MM.get(sheet.get("unit") or "")
    if not size or min(size) <= 0 or factor is None:
        diagnostics.append(_default_page(sheet["id"]))
        return

    # Some readers use $PLIMMAX even when printing model space. The
    # physical page is in mm, but model limits stay in the original units.
    page = doc.layout()
    page.page_setup(size=tuple(s * factor for s in size), units="mm", scale=(1.0, 1.0))
    model = doc.modelspace()
    model.reset_limits(limmax=tuple(size))
    for key in (
        "paper_size",
        "paper_width",
        "paper_height",
        "plot_paper_units",
        "left_margin",
        "bottom_margin",
        "right_margin",
        "top_margin",
    ):
        setattr(model.dxf, key, getattr(page.dxf, key))
    model.use_standard_scale(False)
    model.dxf.scale_numerator = factor
    model.dxf.scale_denominator = 1.0
    model.set_plot_type(2)  # Plot drawing limits, including blank margins.
    doc.header["$TILEMODE"] = 1


def _spatial_filters(doc: Any, rows: list[dict[str, Any]], entities: list[Any]) -> None:
    """Keep each partly visible label or stroke editable behind a per-occurrence spatial filter."""
    from ezdxf.xclip import XClip

    grouped: dict[str, list[tuple[Any, Any]]] = defaultdict(list)
    for row, entity in zip(rows, entities):
        if row["kind"] not in ("TEXT", "LWPOLYLINE", "ELLIPSE"):
            continue
        key = "text_clip" if row["kind"] == "TEXT" else "stroke_clip"
        rings = row.get("source", {}).get("metadata", {}).get(key)
        if rings:
            if entity.dxftype() != row["kind"]:
                raise ValueError(
                    "DXF entity order changed while applying spatial filters"
                )
            grouped[entity.dxf.owner].append((entity, rings))
    if not grouped:
        return
    doc.header["$XCLIPFRAME"] = 0
    for members in grouped.values():
        # A native dimension may already have moved this label into its
        # graphics block. Keep both ownership and the original draw order.
        space = members[0][0].get_layout()
        original = list(space)
        replacements: dict[str, list[Any]] = defaultdict(list)
        for item, rings in members:
            block = doc.blocks.new_anonymous_block()
            space.move_to_layout(item, block)
            for points in rings:
                if not 3 <= len(points) <= 32767 or not all(
                    len(p) == 2 and all(map(math.isfinite, p)) for p in points
                ):
                    kind = "text" if item.dxftype() == "TEXT" else "stroke"
                    raise ValueError(f"Invalid {kind} clipping polygon")
                ref = space.add_blockref(
                    block.name, (0, 0), dxfattribs={"layer": item.dxf.layer}
                )
                XClip(ref).set_block_clipping_path(points)
                replacements[item.dxf.handle].append(ref)
        space.entity_space.clear()
        for entity in original:
            space.entity_space.extend(replacements.get(entity.dxf.handle, [entity]))


def write_layouts(result: IRResult, *, native_annotations: bool) -> DXFResult:
    """Use the IR writer for primitives, then assign paper owners explicitly.

    A VIEWPORT alone is insufficient to carry the name, plot size, active
    tab and nonrectangular boundary of a sheet through a DXF reload.
    """
    ir = _cad2d_ir()
    try:
        import ezdxf
    except ImportError as exc:
        raise ImportError("Install ezkosdic[dxf] to create DXF layouts") from exc
    ir.validate_ir(result.document)
    data = dict(result.document)
    layouts = data.pop("layouts", [])
    model = data["entities"]
    # The writer and all layouts share block, font and linetype tables.
    # Reject unexpected expansion before assigning ownership by position.
    data["entities"] = [*model, *(e for layout in layouts for e in layout["entities"])]
    out = ir.convert_ir_to_dxf_text(data, validate=True, entity_map=False)
    text = _full_ellipse_turns(out.dxf_text)
    doc = ezdxf.read(io.StringIO(text, newline=None))
    # These KOSDIC units use the IR's custom scale. The generic writer
    # defaults custom units to millimetres without scaling coordinates.
    header = data["header"]
    if header["units"] == "custom":
        units = {
            0.001: ezdxf.units.InsertUnits.Microns,
            1e6: ezdxf.units.InsertUnits.Kilometers,
        }
        if header.get("unit_scale_to_mm") in units:
            doc.units = units[header["unit_scale_to_mm"]]
    msp = doc.modelspace()
    if not layouts and "$EXTMIN" in doc.header and "$EXTMAX" in doc.header:
        # ezdxf writes these back from LAYOUT, absent in the IR writer's
        # initial DXF. Preserve the supplied model bounds on round-trip.
        msp.reset_extents(doc.header["$EXTMIN"], doc.header["$EXTMAX"])
    entities = list(msp)
    if len(entities) != len(data["entities"]):
        raise ValueError(
            "DXF writer changed the number of entities. Cannot assign sheets safely"
        )
    # The generic writer can round both angles of a clipped arc to the
    # same value. Restore the IR parameters before moving paper entities.
    blanked = []
    stretched = []
    for block, index, row in _dxf_corrections(data):
        entity = doc.blocks[block][index] if block is not None else entities[index]
        if entity.dxftype() != row["kind"]:
            raise ValueError("DXF entity order changed while restoring geometry")
        if _mask_terminator(row):
            blanked.append(entity)
            continue
        if row.get("metadata", {}).get("kosdic", {}).get("width_insert"):
            stretched.append((row, entity))
            continue
        if row["kind"] == "LWPOLYLINE":
            set_widths(entity, row)
            continue
        if row["kind"] == "TEXT":
            # Rotation carries the baseline direction, including X flips.
            # Reflect the remaining local Y axis about that baseline.
            if row["metadata"]["kosdic"].get("mirrored"):
                entity.dxf.text_generation_flag = 4
            if _vertical_shx(data, row):
                # STYLE group 70, independent of TEXT generation flags.
                doc.styles.get(entity.dxf.style).dxf.flags |= 4
            continue
        first, last = (
            ("start_angle", "end_angle")
            if row["kind"] == "ARC"
            else ("start_param", "end_param")
        )
        entity.dxf.set(first, row[first if row["ccw"] else last])
        entity.dxf.set(last, row[last if row["ccw"] else first])
    cursor = len(model)
    sections: list[tuple[Any, list[dict[str, Any]], list[Any]]] = [
        (msp, model, entities[:cursor])
    ]
    meta = data["source"]["metadata"]
    groups = meta.get("callouts", [])
    diagnostics = list(result.diagnostics)
    if not layouts and meta.get("space") == "paper" and meta.get("sheets"):
        _flat_paper(doc, meta["sheets"][0], diagnostics)
    for i, layout in enumerate(layouts):
        name = layout["name"]
        if i == 0:
            old = doc.layout().name
            if old != name:
                doc.layouts.rename(old, name)
            page: Any = doc.layout(name)
        else:
            page = doc.layouts.new(name)
        page.dxf.taborder = layout["tab_order"]
        if "paper" in layout:
            page.page_setup(
                size=tuple(layout["paper"]["size_mm"]), units="mm", scale=(1.0, 1.0)
            )
        else:
            page.reset_viewports()
            diagnostics.append(
                _default_page(layout["metadata"]["kosdic"]["sheet"]["id"])
            )
        for v in page.query("VIEWPORT"):
            if v.dxf.id == 1:
                v.dxf.layer = "0"
        for j, window in enumerate(layout["viewports"], 2):
            _viewport(doc, page, window, j)
        paper = entities[cursor : cursor + len(layout["entities"])]
        for item in paper:
            msp.move_to_layout(item, page)
        cursor += len(paper)
        if native_annotations:
            from ._annotation_dxf import convert

            # The paper pass can reuse the same STEP id and order as
            # the model pass, with different transformed reference points.
            page_groups = layout["metadata"]["kosdic"].get("callouts", [])
            diagnostics.extend(
                convert(doc, [(page, layout["entities"], paper)], page_groups)
            )
    if native_annotations:
        from ._annotation_dxf import convert, dimension_defaults

        for name, block in data["tables"]["blocks"].items():
            sections.append(
                (doc.blocks[name], block["entities"], list(doc.blocks[name]))
            )
        diagnostics.extend(convert(doc, sections, groups))
        dimension_defaults(doc)
    if blanked:
        from ._annotation_dxf import mask_terminators

        # The outline can now belong to paper space or to the anonymous
        # graphics block of a native dimension. Follow its final owner.
        mask_terminators(blanked)
    if layouts or meta.get("space") == "paper":
        _spatial_filters(doc, data["entities"], entities)
    if stretched:
        # The aperture remains in paper coordinates. Resolve any
        # anisotropic insertion inside the filtered block.
        restore_width_blocks(doc, stretched)
    if layouts:
        doc.layouts.set_active_layout(next(p["name"] for p in layouts if p["active"]))
        doc.header["$TILEMODE"] = 0
        doc.header["$MAXACTVP"] = min(
            64, max(2, max(len(p["viewports"]) + 1 for p in layouts))
        )
    out_stream = io.StringIO()
    doc.write(out_stream)
    encoded = doc.encode(out_stream.getvalue())
    return DXFResult(
        encoded, tuple(diagnostics), result.statistics, tuple(out.warnings)
    )
