"""Run opt-in local checks on a directory of KOSDIC files.

No example drawings are downloaded, stored in the package, or sent elsewhere.
DXF mode also checks the emitted files with an independent reader.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import ezkosdic

_MM = {"um": 0.001, "mm": 1.0, "cm": 10.0, "m": 1000.0, "km": 1e6}


def close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=2e-10, abs_tol=1e-8)


def match_pair(expected, actual) -> bool:
    return close(expected[0], actual[0]) and close(expected[1], actual[1])


def check_terminator_mask(row: dict[str, Any], mask: Any, polygon=None) -> None:
    if mask is None or mask.dxftype() != "WIPEOUT":
        raise ValueError("Missing WIPEOUT before a blanked terminator")
    if mask.dxf.layer != row["layer"]:
        raise ValueError("Terminator mask is on the wrong layer")
    path = mask.boundary_path_wcs()
    if len(path) < 4 or not match_pair(path[0], path[-1]):
        raise ValueError("Open or empty terminator mask")
    if polygon is not None:
        expected = polygon
    elif row["kind"] == "LWPOLYLINE":
        expected = row["vertices"]
    else:
        x, y = row["center"]
        u, v = row.get("major_axis", (row.get("radius"), 0))
        ratio = row.get("ratio", 1)
        expected = [
            (
                x + u * math.cos(t) - v * ratio * math.sin(t),
                y + v * math.cos(t) + u * ratio * math.sin(t),
            )
            for t in (math.tau * i / 96 for i in range(96))
        ]
    if len(path) != len(expected) + 1 or any(
        not match_pair(p, q) for p, q in zip(expected, path)
    ):
        raise ValueError("Mask does not follow the terminator outline")


def check_width_insert(row: dict[str, Any], ref: Any, frame: dict[str, Any]) -> None:
    """Verify the actual block, pen and world-space endpoints after reload."""
    if ref.dxftype() != "INSERT" or not all(
        close(frame[key], ref.dxf.get(key, default))
        for key, default in (("xscale", 1), ("yscale", 1), ("rotation", 0))
    ):
        raise ValueError("Missing polyline placement or incorrect scales")
    (curve,) = ref.doc.blocks[ref.dxf.name]
    if (
        curve.dxftype() != "LWPOLYLINE"
        or curve.dxf.layer != ref.dxf.layer
        or curve.dxf.layer != row["layer"]
        or curve.dxf.const_width
        or curve.dxf.lineweight
    ):
        raise ValueError("Invalid wide polyline in scaled block")
    matrix = ref.matrix44()
    vertices = curve.get_points("xyseb")
    widths = row["source"]["metadata"]["segment_widths"]
    if row["kind"] == "ELLIPSE":
        start, end = row["start_param"], row["end_param"]
        closed = abs(end - start) == math.tau
        if closed:
            start, sweep = frame["start"], frame["sweep"]
        else:
            sweep = (
                (end - start) % math.tau if row["ccw"] else -((start - end) % math.tau)
            )
        x, y = row["major_axis"]
        u, v = row["center"]
        ratio = row["ratio"]
        angles = [4 * math.atan(p[4]) for p in vertices]
        if not close(sum(angles), sweep) or curve.closed != closed:
            raise ValueError("Elliptical bulge sweep or closure mismatch")
        positions = []
        a, b = widths[0]
        widths = []
        offset = 0.0
        for angle in angles:
            t = start + offset
            positions.append(
                (
                    u + x * math.cos(t) - y * ratio * math.sin(t),
                    v + y * math.cos(t) + x * ratio * math.sin(t),
                )
            )
            if angle:
                widths.append(
                    [a + (b - a) * w / sweep for w in (offset, offset + angle)]
                )
            offset += angle
    else:
        positions = row["vertices"]
        if curve.closed != row["closed"] or any(p[4] for p in vertices):
            raise ValueError("Unexpected bulge or closure on a straight edge")
    if not curve.closed:
        widths = [*widths, [0, 0]]
    if len(positions) != len(vertices) or len(vertices) != len(widths):
        raise ValueError("Wrong number of transformed polyline vertices")
    for p, w, vertex in zip(positions, widths, vertices):
        point = matrix.transform((vertex[0], vertex[1], 0))
        if not match_pair(p, point) or not match_pair(w, vertex[2:]):
            raise ValueError("Transformed polyline position or pen width mismatch")


def check_item(row: dict[str, Any], item: Any) -> None:
    """Check source IR against the DXF records including actual text and positions."""
    if frame := row.get("metadata", {}).get("kosdic", {}).get("width_insert"):
        check_width_insert(row, item, frame)
        return
    kind = row["kind"]
    if item.dxftype() != kind:
        raise ValueError(f"Expected {kind}, got {item.dxftype()}")
    attrs = item.dxf
    if attrs.layer != row.get("layer", "0"):
        raise ValueError(f"Layer mismatch on {kind}")
    pairs = {
        "LINE": (("p1", "start"), ("p2", "end")),
        "CIRCLE": (("center", "center"),),
        "ARC": (("center", "center"),),
        "POINT": (("position", "location"),),
        "INSERT": (("insert", "insert"),),
        "ELLIPSE": (("center", "center"), ("major_axis", "major_axis")),
    }
    for field, attr in pairs.get(kind, ()):
        if not match_pair(row[field], getattr(attrs, attr)):
            raise ValueError(f"Coordinate mismatch on {kind}.{field}")
    if kind in {"CIRCLE", "ARC"} and not close(row["radius"], attrs.radius):
        raise ValueError(f"Radius mismatch on {kind}")
    if kind == "ARC":
        a, b = row["start_angle"], row["end_angle"]
        if not row["ccw"]:
            a, b = b, a
        if a != b and attrs.start_angle == attrs.end_angle:
            raise ValueError("DXF collapsed an arc to equal angles")
        if not all(
            close(0, math.remainder(u - v, 360))
            for u, v in [(a, attrs.start_angle), (b, attrs.end_angle)]
        ):
            raise ValueError("Arc orientation mismatch")
    if kind == "ELLIPSE":
        start, end = row["start_param"], row["end_param"]
        if not row["ccw"]:
            start, end = end, start
        if start != end and attrs.start_param == attrs.end_param:
            raise ValueError("DXF collapsed an ellipse to equal parameters")
        if not (
            close(start, attrs.start_param)
            and close(end, attrs.end_param)
            and close(row["ratio"], attrs.ratio)
        ):
            raise ValueError("Ellipse parameter mismatch")
    if kind == "TEXT":
        if attrs.text != row["text"]:
            raise ValueError("Text mismatch")
        anchor = attrs.align_point if attrs.halign or attrs.valign else attrs.insert
        if not match_pair(row["insert"], anchor) or not close(
            attrs.height, row["height"]
        ):
            raise ValueError("Text placement mismatch")
        if not close(0, math.remainder(row["rotation"] - attrs.rotation, 360)):
            raise ValueError("Text rotation mismatch")
        if not close(attrs.width, row["width_factor"]) or not close(
            attrs.oblique, row["oblique_deg"]
        ):
            raise ValueError("Text width or oblique angle mismatch")
        if (
            attrs.halign != {"left": 0, "center": 1, "right": 2}[row["halign"]]
            or attrs.valign
            != {"baseline": 0, "bottom": 1, "middle": 2, "top": 3}[row["valign"]]
        ):
            raise ValueError("Text alignment mismatch")
        if attrs.text_generation_flag != (
            4 if row["metadata"]["kosdic"]["mirrored"] else 0
        ):
            raise ValueError("Text reflection mismatch")
        if attrs.style.casefold() != row["style"].casefold():
            raise ValueError("Text style mismatch")
        style = item.doc.styles.get(attrs.style).dxf
        vertical = row["metadata"]["kosdic"]["path"] == "down" and bool(style.bigfont)
        if bool(style.flags & 4) != vertical:
            raise ValueError("Vertical text style mismatch")
    if kind == "LWPOLYLINE":
        if item.closed != row["closed"] or len(item) != len(row["vertices"]):
            raise ValueError("Polyline vertex count or closure mismatch")
        if not all(
            match_pair(a, b) for a, b in zip(row["vertices"], item.get_points("xy"))
        ):
            raise ValueError("Polyline vertex mismatch")
        if any(
            not close(a[2] if len(a) > 2 else 0.0, b[2])
            for a, b in zip(row["vertices"], item.get_points("xyb"))
        ):
            raise ValueError("Polyline bulge mismatch")
        widths = row.get("metadata", {}).get("kosdic", {}).get("segment_widths")
        if widths:
            expected = widths if row["closed"] else [*widths, (0, 0)]
            if len(expected) != len(item) or not all(
                match_pair(a, b) for a, b in zip(expected, item.get_points("se"))
            ):
                raise ValueError("Polyline start or end width mismatch")
            if attrs.const_width or attrs.lineweight != 0:
                raise ValueError("Polyline geometric width overridden by a pen")
    if kind == "HATCH":
        if (
            len(row["loops"]) != len(item.paths)
            or bool(attrs.solid_fill) != row["solid"]
        ):
            raise ValueError("Hatch loop count or fill mismatch")
        for loop, path in zip(row["loops"], item.paths):
            if len(path.vertices) != len(loop["vertices"]):
                raise ValueError("Hatch vertex count mismatch")
            for a, b in zip(loop["vertices"], path.vertices):
                if not match_pair(a, b) or not close(a[2] if len(a) > 2 else 0.0, b[2]):
                    raise ValueError("Hatch vertex or bulge mismatch")
        if not row["solid"] and len(item.pattern.lines) != len(row["pattern_lines"]):
            raise ValueError("Hatch pattern mismatch")
    if kind == "INSERT":
        if attrs.name != row["block"]:
            raise ValueError("Block reference mismatch")
        m = item.matrix44()
        for x, y in [(1.0, 0.0), (0.0, 1.0)]:
            a, b, c, d, tx, ty = row["transform"]
            if not match_pair(
                (a * x + c * y + tx, b * x + d * y + ty), m.transform((x, y, 0))
            ):
                raise ValueError("Block transform mismatch")
    if kind == "SPLINE":
        if row["degree"] != attrs.degree or len(row["control_points"]) != len(
            item.control_points
        ):
            raise ValueError("Spline degree or control count mismatch")
        if not all(
            match_pair(a, b) for a, b in zip(row["control_points"], item.control_points)
        ):
            raise ValueError("Spline control point mismatch")
        if len(row["knots"]) != len(item.knots) or not all(
            close(a, b) for a, b in zip(row["knots"], item.knots)
        ):
            raise ValueError("Spline knot mismatch")


def check_dxf(result: ezkosdic.IRResult, path: Path) -> None:
    import ezdxf
    from cad2d_ir.fonts import style_font
    from ezdxf.xclip import XClip

    document = result.document
    out = result.to_dxf()
    if out.warnings:
        raise ValueError(f"DXF writer returned {len(out.warnings)} warnings")
    path.write_bytes(out.data)
    dxf = ezdxf.readfile(path)
    for name, style in document["tables"]["text_styles"].items():
        actual_style = dxf.styles.get(name)
        # DXF group 3 is a file, even if the IR carries a family name.
        expected = style_font(style.get("font"), style.get("family"))
        big = style.get("big_font")
        if actual_style.dxf.font.casefold() != expected.file.casefold():
            raise ValueError("Text style font mismatch")
        if (
            expected.family
            and actual_style.get_extended_font_data()[0] != expected.family
        ):
            raise ValueError("Text style family mismatch")
        if big and actual_style.dxf.bigfont.casefold() != big.casefold():
            raise ValueError("Text style BIGFONT mismatch")
    header = document["header"]
    if header["units"] == "custom":
        expected_units = {0.001: 13, 1e6: 7}[header["unit_scale_to_mm"]]
    else:
        expected_units = {"unknown": 0, "mm": 4, "cm": 5, "m": 6}[header["units"]]
    if dxf.header["$INSUNITS"] != expected_units:
        raise ValueError("DXF drawing unit mismatch")
    meta = document["source"]["metadata"]
    if meta.get("space") == "paper":
        (source_sheet,) = meta["sheets"]
        size = source_sheet["size"]
        factor = _MM.get(source_sheet["unit"])
        if size and min(size) > 0 and factor:
            if (
                dxf.header["$TILEMODE"] != 1
                or not match_pair(size, dxf.header["$LIMMAX"])
                or not match_pair([s * factor for s in size], dxf.header["$PLIMMAX"])
            ):
                raise ValueError("Flattened sheet print limits mismatch")
        elif not any(d.code == "default-dxf-paper" for d in out.diagnostics):
            raise ValueError("Missing diagnostic for default print size")
    if (
        not len(dxf.modelspace())
        and not document.get("layouts")
        and document["source"]["metadata"].get("space") != "paper"
    ):
        raise ValueError("Empty model space")
    sections = [(document["entities"], dxf.modelspace())]
    for name, block in document["tables"]["blocks"].items():
        sections.append((block["entities"], dxf.blocks[name]))
    if document.get("layouts"):
        if len(dxf.layouts) != len(document["layouts"]) + 1:
            raise ValueError("Wrong number of paper-space tabs")
        for sheet in document["layouts"]:
            page = dxf.layout(sheet["name"])
            if sheet["active"] and dxf.layout().name != sheet["name"]:
                raise ValueError("Wrong active layout")
            if "paper" in sheet and not match_pair(
                sheet["paper"]["size_mm"], (page.dxf.paper_width, page.dxf.paper_height)
            ):
                raise ValueError("Paper size mismatch")
            actual = [v for v in page.query("VIEWPORT") if v.dxf.id != 1]
            if len(actual) != len(sheet["viewports"]):
                raise ValueError("Viewport count mismatch")
            handles = set()
            for vp, expected in zip(actual, sheet["viewports"]):
                meta = expected["metadata"]["kosdic"]
                m = vp.get_transformation_matrix()
                a, b, c, d, tx, ty = meta["model_to_paper"]
                for x, y in [(0, 0), (1, 0), (0, 1)]:
                    if not match_pair(
                        (a * x + c * y + tx, b * x + d * y + ty), m.transform((x, y, 0))
                    ):
                        raise ValueError("Viewport transformation mismatch")
                if set(vp.frozen_layers) != set(expected["frozen_layers"]):
                    raise ValueError("Viewport frozen layers mismatch")
                if vp.has_extended_clipping_path != ("clip" in meta):
                    raise ValueError("Viewport clipping path mismatch")
                if "clip" in meta:
                    handle = vp.dxf.clipping_boundary_handle
                    handles.add(handle)
                    check_item(
                        {**meta["clip"], "layer": expected["layer"]},
                        dxf.entitydb[handle],
                    )
            sections.append(
                (
                    sheet["entities"],
                    [
                        e
                        for e in page
                        if e.dxftype() != "VIEWPORT" and e.dxf.handle not in handles
                    ],
                )
            )
    for rows, drawing in sections:
        records = iter(drawing)
        for row in rows:
            source = row.get("source", {}).get("metadata", {})
            if rings := source.get("text_clip") or source.get("stroke_clip"):
                primitive = None
                for ring in rings:
                    ref = next(records, None)
                    if ref is None or ref.dxftype() != "INSERT":
                        raise ValueError("Missing clipped primitive reference")
                    if ref.dxf.layer != row["layer"] or ref.dxf.insert.magnitude:
                        raise ValueError("Clipped primitive layer or origin changed")
                    clip = XClip(ref)
                    vertices = clip.get_wcs_clipping_path().vertices
                    if (
                        not clip.is_clipping_enabled
                        or clip.is_inverted_clip
                        or clip.get_xclip_frame_policy() != 0
                        or len(vertices) != len(ring)
                        or not all(match_pair(p, q) for p, q in zip(ring, vertices))
                    ):
                        raise ValueError("Spatial filter boundary mismatch")
                    (item,) = dxf.blocks[ref.dxf.name]
                    if primitive is not None and item is not primitive:
                        raise ValueError("Clipped primitive copied across islands")
                    primitive = item
                    check_item(row, item)
                continue
            blanked = source.get("blanked")
            if (
                blanked
                and row["kind"] == "HATCH"
                and all(ring["is_outer"] for ring in row["loops"])
            ):
                for ring in row["loops"]:
                    check_terminator_mask(row, next(records, None), ring["vertices"])
                continue
            if blanked and (
                row["kind"] == "CIRCLE"
                or row.get("closed")
                or (
                    row["kind"] == "ELLIPSE"
                    and abs(row["end_param"] - row["start_param"]) == math.tau
                )
            ):
                check_terminator_mask(row, next(records, None))
            item = next(records, None)
            if item is None:
                raise ValueError(f"Missing DXF entity for {row['id']}")
            check_item(row, item)
        if next(records, None) is not None:
            raise ValueError("Unexpected trailing DXF entities")
    audit = dxf.audit()
    if audit.errors or audit.fixes:
        raise ValueError(
            f"DXF audit found {len(audit.errors)} errors and {len(audit.fixes)} repairs"
        )


def check_svg(
    doc: ezkosdic.Document, sheet: ezkosdic.Sheet, shx_fonts: tuple[Path, ...] = ()
) -> Counter[str]:
    """Reparse the sheet and compare its labels, glyphs and viewport masks."""
    assert sheet.size is not None
    root = ElementTree.fromstring(doc.to_svg(sheet_id=sheet.id, shx_fonts=shx_fonts))
    box = [float(x) for x in root.attrib["viewBox"].split()]
    group = root.find("{*}g")
    if group is None:
        raise ValueError("Missing SVG sheet")
    transform = group.attrib["transform"]
    units = (
        float(transform[6 : transform.index(")")])
        if transform.startswith("scale(")
        else 1.0
    )
    if (
        box[:2] != [0, 0]
        or len(box) != 4
        or not all(
            math.isclose(actual, original * units, rel_tol=2e-10)
            for original, actual in zip(sheet.size, box[2:])
        )
    ):
        raise ValueError("SVG viewBox mismatch")
    scale = _MM.get(sheet.unit) if sheet.unit is not None else None
    if scale:
        for attr, length in zip(("width", "height"), sheet.size):
            size = root.attrib[attr]
            if not size.endswith("mm") or not math.isclose(
                float(size[:-2]), length * scale, rel_tol=2e-10
            ):
                raise ValueError("SVG physical size mismatch")
    # SVG retains uncut objects, including labels completely outside the view.
    paper = doc.to_paper(sheet_id=sheet.id, clip=False)
    labels = [
        e.geometry for e in paper.entities if isinstance(e.geometry, ezkosdic.Text)
    ]
    nodes = [
        node
        for node in root.iter()
        if node.tag.endswith("}text") or node.get("role") == "img"
    ]
    if len(nodes) != len(labels):
        raise ValueError("SVG text count mismatch")
    counts: Counter[str] = Counter()
    if shx_fonts:
        counts.update(shx_labels=0, shx_glyphs=0, shx_fallback_labels=0)
    paths = {
        "#" + path.attrib["id"]
        for path in root.findall("{*}defs/{*}path")
        if path.get("d", "").startswith("M")
    }
    for node, label in zip(nodes, labels):
        if node.get("role") == "img":
            if not shx_fonts or node.get("aria-label") != label.text:
                raise ValueError("SVG stroke label mismatch")
            if node.findtext("{*}title") != label.text:
                raise ValueError("SVG stroke title mismatch")
            uses = node.findall("{*}use")
            if not uses or any(
                u.get("{http://www.w3.org/1999/xlink}href") not in paths for u in uses
            ):
                raise ValueError("Missing or broken SVG glyph reference")
            counts.update(shx_labels=1, shx_glyphs=len(uses))
        elif shx_fonts and label.text.strip():
            counts["shx_fallback_labels"] += 1
        if label.text.isprintable() and "".join(node.itertext()) != label.text:
            raise ValueError("SVG label mismatch")
    expected = set()
    for i, view in enumerate(paper.views):
        if view.window_clip and view.window:
            expected.add(f"window{i}")
        if view.boundary:
            expected.add(f"shape{i}")
    if units != 1.0:
        # A single-axis symbol may use rescaled SVG units and no masks.
        # Independently verify that no cut or shape boundary was lost.
        placed = doc.to_paper(sheet_id=sheet.id)
        if (
            placed.clipped_count
            or placed.outside_count
            or any(v.boundary for v in paper.views)
            or paper.entities != placed.entities
            or not all(e.kind == "line" for e in placed.entities)
        ):
            raise ValueError("SVG normalization lost a camera cut")
        expected.clear()
    check_svg_clips(root, paper, expected)
    return counts


def check_svg_clips(
    root: ElementTree.Element, paper: ezkosdic.Drawing, cameras: set[str]
) -> None:
    """Check viewport masks separately from contours that trim dashed pens."""
    pens = {
        i: item
        for i, item in enumerate(paper.entities)
        if item.style.dashes and any(a or b for a, b in item.source.segment_widths)
    }
    declared: set[str] = set()
    contours: dict[str, str] = {}
    for mask in root.findall(".//{*}clipPath"):
        name = mask.attrib["id"]
        if name in declared:
            raise ValueError("Duplicate SVG clip path")
        declared.add(name)
        if name in cameras:
            continue
        match = re.fullmatch(r"width([0-9]+)-([0-9]+)", name)
        if not match or int(match[1]) not in pens:
            raise ValueError("Unexpected SVG clip path")
        item = pens[int(match[1])]
        path = mask.find("{*}path")
        if (
            int(match[2]) >= len(item.source.segment_widths)
            or path is None
            or not path.get("d", "").endswith("Z")
        ):
            raise ValueError("Invalid SVG width contour")
        contours[name] = str(item.entity_id)
    if not cameras <= declared:
        raise ValueError("Missing SVG viewport clip path")
    for i, item in pens.items():
        # Detect losing a tapered edge's contour and its reference together.
        # Degenerate straight edges may be omitted and shift the part indices.
        shape = item.geometry
        widths = item.source.segment_widths
        if isinstance(shape, ezkosdic.Line) and shape.start == shape.end:
            continue
        if isinstance(shape, ezkosdic.Polyline) and (
            len(shape.points) != len(widths) + 1
            or any(p == q for p, q in zip(shape.points, shape.points[1:]))
        ):
            continue
        for j, (a, b) in enumerate(widths):
            if a != b and f"width{i}-{j}" not in contours:
                raise ValueError("Missing SVG width contour")

    used = set()
    for node in root.findall(".//*[@clip-path]"):
        match = re.fullmatch(r"url\(#([^)]+)\)", node.attrib["clip-path"])
        if not match or match[1] not in declared:
            raise ValueError("Broken SVG clip path reference")
        name = match[1]
        if name in contours:
            if (
                not node.tag.endswith("}path")
                or node.get("data-entity") != contours[name]
            ):
                raise ValueError("Mismatched SVG width contour")
        elif not node.tag.endswith("}g"):
            raise ValueError("Misplaced SVG viewport clip path")
        used.add(name)
    # Empty views can have declared windows without a group of visible entities.
    if not contours.keys() <= used:
        raise ValueError("Unused SVG width contour")
    for i in {
        e.source.view_index for e in paper.entities if e.source.view_index is not None
    }:
        if not (cameras & {f"window{i}", f"shape{i}"}) <= used:
            raise ValueError("Unused SVG viewport clip path")


def check_stp(doc: ezkosdic.Document) -> None:
    """Compare the expanded payload with the original cabinet, in file order."""
    plain = ezkosdic.loads(doc.stp_bytes)
    if (
        plain.info.container != "stp"
        or plain.info.version != doc.info.version
        or plain.info.metadata != doc.info.metadata
        or plain.info.record_counts != doc.info.record_counts
        or plain.header != doc.header
        or plain.preview_png() != doc.preview_png()
        or plain.ids() != doc.ids()
    ):
        raise ValueError(
            "KOS and STP differ in their headers, previews or instance index"
        )
    for first, second in zip(doc.entities(), plain.entities()):
        if first != second:
            raise ValueError(f"KOS and STP differ at #{first.id}")


def _check_files(
    root: Path,
    paths: list[Path],
    dxf: str,
    compare_stp: bool,
    layouts: bool,
    shx_fonts: tuple[Path, ...],
) -> dict[str, Any]:
    if dxf != "none" or layouts:
        import cad2d_ir
        from jsonschema_rs import Draft202012Validator

        validator = Draft202012Validator(cad2d_ir.load_schema())
    totals: Counter[str] = Counter()
    kinds: Counter[str] = Counter()
    records: Counter[str] = Counter()
    diagnostics: Counter[str] = Counter()
    failures: Counter[str] = Counter()
    examples: dict[str, list[str]] = {}
    distinct: set[bytes] = set()
    modes = {"both": (True, False), "blocks": (True,), "flat": (False,), "none": ()}
    with tempfile.TemporaryDirectory(prefix="ezkosdic-dxf-") as folder:
        output = Path(folder) / "check.dxf"
        for n, path in enumerate(paths, 1):
            try:
                doc = ezkosdic.readfile(path)
                info = doc.info
                if info.has_preview and not doc.preview_png():
                    raise ValueError("Invalid embedded preview")
                if info.trailer_matches is False:
                    raise ValueError("CAB trailer differs from HEADER")
                if compare_stp and info.container == "kos":
                    check_stp(doc)
                    totals["compared_stp"] += 1
                distinct.add(hashlib.sha256(doc.stp_bytes).digest())
                totals.update(
                    parsed=1,
                    instances=len(doc),
                    reference_occurrences=info.reference_count or 0,
                    complex_instances=info.complex_count or 0,
                    previews=int(info.has_preview),
                )
                records.update(info.record_counts)
                drawing = doc.to_drawing()
                if not drawing.entities:
                    raise ValueError("Empty drawing")
                kinds.update(e.kind for e in drawing.entities)
                totals.update(
                    drawn=1,
                    placements=len(drawing.placements),
                    hidden=drawing.hidden_count,
                    skipped_drawing=drawing.skipped_count,
                    normalized_closures=drawing.normalized_closures,
                )
                diagnostics.update(issue.code for issue in drawing.diagnostics)
                if layouts or shx_fonts:
                    paper = doc.to_paper(stroke_mode="mask")
                    totals.update(
                        sheets=len(paper.sheets),
                        images=len(paper.views),
                        callouts=len(paper.callouts),
                        annotation_items=sum(
                            e.source.callout_id is not None for e in paper.entities
                        ),
                        paper_items=len(paper.entities),
                        paper_clipped=paper.clipped_count,
                        paper_outside=paper.outside_count,
                        paper_text_filters=sum(
                            len(e.source.text_clip)
                            for e in paper.entities
                            if e.kind == "text" and e.geometry.text
                        ),
                        paper_stroke_filters=sum(
                            len(e.source.stroke_clip) for e in paper.entities
                        ),
                    )
                    diagnostics.update("paper: " + d.code for d in paper.diagnostics)
                    for sheet in paper.sheets:
                        if sheet.size and min(sheet.size) > 0:
                            totals.update(check_svg(doc, sheet, shx_fonts))
                            totals["svg_sheets"] += 1
                        else:
                            totals["svg_missing_size"] += 1
                if layouts:
                    selections = [
                        ("layout", None),
                        *(("paper", s.id) for s in paper.sheets),
                    ]
                    for space, selected in selections:
                        result = doc.to_ir(space=space, sheet_id=selected)
                        validator.validate(result.document)
                        totals["schema_" + space] += 1
                        check_dxf(result, output)
                        totals["dxf_" + space] += 1
                        totals["viewports"] += sum(
                            len(s["viewports"])
                            for s in result.document.get("layouts", [])
                        )
                        for attr in ("converted", "approximated", "skipped"):
                            totals[f"{space}_{attr}"] += getattr(
                                result.statistics, attr
                            )
                selections = [(None, None)]
                if (
                    len(drawing.views) > 1
                    or len(drawing.sheets) > 1
                    or (
                        drawing.views
                        and any(e.source.view_index is None for e in drawing.entities)
                    )
                ):
                    selections = list(
                        dict.fromkeys((v.sheet_id, v.id) for v in drawing.views)
                    )
                    if not selections:
                        selections = [(sheet.id, None) for sheet in drawing.sheets]
                for sid, vid in selections:
                    for blocks in modes[dxf]:
                        label = "blocks" if blocks else "flat"
                        result = doc.to_ir(
                            preserve_blocks=blocks, sheet_id=sid, view_id=vid
                        )
                        validator.validate(result.document)
                        totals[f"schema_{label}"] += 1
                        check_dxf(result, output)
                        totals[f"dxf_{label}"] += 1
                        for attr in ("converted", "approximated", "skipped"):
                            totals[f"{label}_{attr}"] += getattr(
                                result.statistics, attr
                            )
                        diagnostics.update(
                            f"{label}: {d.message}"
                            for d in result.diagnostics
                            if d.code.startswith("export-")
                        )
            except Exception as exc:  # noqa: BLE001 - count individual failures across all readers
                message = f"{type(exc).__name__} {str(exc)[:160]}"
                failures[message] += 1
                if len(examples.setdefault(message, [])) < 3:
                    examples[message].append(str(path.relative_to(root)))
            if n % 1000 == 0:
                print(
                    f"{n}/{len(paths)} checked, {sum(failures.values())} failures",
                    file=sys.stderr,
                )
    return {
        "files": len(paths),
        "hashes": distinct,
        "totals": totals,
        "geometry": kinds,
        "diagnostics": diagnostics,
        "record_totals": records,
        "failures": failures,
        "examples": examples,
    }


def run(
    root: Path,
    dxf: str,
    *,
    compare_stp: bool = False,
    layouts: bool = False,
    shx_fonts: tuple[Path, ...] = (),
    jobs: int = 1,
) -> dict[str, Any]:
    paths = sorted(
        p
        for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in {".kos", ".stp"}
    )
    if not paths:
        raise ValueError("No KOSDIC files found")
    if jobs < 1:
        raise ValueError("jobs must be positive")
    jobs = min(jobs, len(paths))
    if jobs == 1:
        result = _check_files(root, paths, dxf, compare_stp, layouts, shx_fonts)
    else:
        # Interleave paths to spread large drawings across workers.
        # Each process owns its temporary file and DXF reader state.
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            pending = [
                pool.submit(
                    _check_files,
                    root,
                    paths[i::jobs],
                    dxf,
                    compare_stp,
                    layouts,
                    shx_fonts,
                )
                for i in range(jobs)
            ]
            result = pending[0].result()
            for future in pending[1:]:
                part = future.result()
                result["files"] += part["files"]
                result["hashes"].update(part["hashes"])
                for key in (
                    "totals",
                    "geometry",
                    "diagnostics",
                    "record_totals",
                    "failures",
                ):
                    result[key].update(part[key])
                for msg, files in part["examples"].items():
                    current = result["examples"].setdefault(msg, [])
                    current.extend(files[: 3 - len(current)])
    result["unique_stp"] = len(result.pop("hashes"))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--dxf", choices=("both", "flat", "blocks", "none"), default="none"
    )
    parser.add_argument(
        "--compare-stp",
        action="store_true",
        help="Re-read the expanded STEP bytes and compare every record",
    )
    parser.add_argument(
        "--layouts",
        action="store_true",
        help="Check each flattened sheet, SVG and native DXF paper layout",
    )
    parser.add_argument(
        "--shx-font",
        action="append",
        type=Path,
        metavar="FILE",
        help="Check SVG stroke paths and count live fallbacks. Repeat for a BIGFONT",
    )
    parser.add_argument(
        "--jobs", type=int, default=1, help="Parallel workers for large directories"
    )
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    result = run(
        args.directory,
        args.dxf,
        compare_stp=args.compare_stp,
        layouts=args.layouts,
        shx_fonts=tuple(args.shx_font or ()),
        jobs=args.jobs,
    )
    print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
    return int(bool(result["failures"]))


if __name__ == "__main__":
    raise SystemExit(main())
