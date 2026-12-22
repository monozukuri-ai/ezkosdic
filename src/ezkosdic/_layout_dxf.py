"""Write LAYOUT objects, physical paper and clipped VIEWPORTs in ezkosdic."""

from __future__ import annotations

import io
import math
from typing import Any

from .export import DXFResult, IRResult, _cad2d_ir, _full_ellipse_turns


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
    msp = doc.modelspace()
    entities = list(msp)
    if len(entities) != len(data["entities"]):
        raise ValueError(
            "DXF writer changed the number of entities. Cannot assign sheets safely"
        )
    cursor = len(model)
    sections: list[tuple[Any, list[dict[str, Any]], list[Any]]] = [
        (msp, model, entities[:cursor])
    ]
    groups = data["source"]["metadata"].get("callouts", [])
    diagnostics = list(result.diagnostics)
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
        from ._annotation_dxf import convert

        for name, block in data["tables"]["blocks"].items():
            sections.append(
                (doc.blocks[name], block["entities"], list(doc.blocks[name]))
            )
        diagnostics.extend(convert(doc, sections, groups))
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
