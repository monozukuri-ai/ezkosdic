"""Optional CAD 2D IR and DXF output. No global format registration."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import PureWindowsPath
from typing import Any, Literal

from ._fonts import dxf_fonts, font_map_keys, substitute
from ._ir_geometry import UnsupportedGeometry, geometry_fields, wide_polyline
from ._widths import IDENTITY, width_frame
from .document import Diagnostic, Document, StrokeMode
from .drawing import Callout, Drawing, Placement, Source, Style, Text

IR_VERSION = "0.3.0"
_COLORS: dict[str, int | str] = {
    "red": 1,
    "yellow": 2,
    "green": 3,
    "cyan": 4,
    "blue": 5,
    "magenta": 6,
    "white": 7,
    "black": "#000000",
    "bylayer": 256,
    "byblock": 0,
}
_INVALID_NAME = re.compile(r'[<>/\\":;?*|=,\x00-\x1f]')


@dataclass(frozen=True)
class Statistics:
    """Counts of placed primitives before optional block deduplication."""

    converted: int
    approximated: int
    skipped: int
    hidden: int
    clipped: int = 0
    outside: int = 0


@dataclass(frozen=True)
class IRResult:
    document: dict[str, Any]
    diagnostics: tuple[Diagnostic, ...]
    statistics: Statistics

    def to_dxf(self, *, native_annotations: bool = False) -> DXFResult:
        """Write exactly this IR document using the optional CAD 2D IR writer."""
        meta = self.document.get("source", {}).get("metadata", {})
        if (
            self.document.get("layouts")
            or meta.get("space") == "paper"
            or self.document.get("header", {}).get("units") == "custom"
            or (native_annotations and meta.get("callouts"))
            or any(_dxf_corrections(self.document))
        ):
            from ._layout_dxf import write_layouts

            return write_layouts(self, native_annotations=native_annotations)
        ir = _cad2d_ir()
        out = ir.convert_ir_to_dxf_text(self.document, validate=True, entity_map=False)
        text = _full_ellipse_turns(out.dxf_text)
        data = ir.dxf_text_to_bytes(text, out.encoding)
        return DXFResult(data, self.diagnostics, self.statistics, tuple(out.warnings))


@dataclass(frozen=True)
class DXFResult:
    data: bytes
    diagnostics: tuple[Diagnostic, ...]
    statistics: Statistics
    warnings: tuple[str, ...]


def _vertical_shx(data: dict[str, Any], row: dict[str, Any]) -> bool:
    # Only the KOSDIC SHX pairs supply a verified vertical writing mode.
    # The IR stores the text path in metadata, outside its STYLE table.
    if row.get("metadata", {}).get("kosdic", {}).get("path") != "down":
        return False
    style = data["tables"]["text_styles"][row["style"]]
    return bool(style.get("big_font"))


def _mask_terminator(row: dict[str, Any]) -> bool:
    if not row.get("source", {}).get("metadata", {}).get("blanked"):
        return False
    # A clipped, open edge no longer bounds the original opaque area.
    kind = row["kind"]
    return (
        kind == "CIRCLE"
        or (
            kind == "HATCH"
            and row.get("solid")
            and all(loop["is_outer"] for loop in row["loops"])
        )
        or (kind == "LWPOLYLINE" and row["closed"])
        or (
            kind == "ELLIPSE" and abs(row["end_param"] - row["start_param"]) == math.tau
        )
    )


def _dxf_corrections(
    data: dict[str, Any],
) -> Iterator[tuple[str | None, int, dict[str, Any]]]:
    """Find terminators, widths, text flags and conic endpoints to restore in DXF."""
    sections: list[tuple[str | None, list[dict[str, Any]]]] = [(None, data["entities"])]
    sections.extend(
        (name, block["entities"]) for name, block in data["tables"]["blocks"].items()
    )
    for name, rows in sections:
        for index, row in enumerate(rows):
            if _mask_terminator(row):
                yield name, index, row
                continue
            if row["kind"] == "LWPOLYLINE":
                if row.get("metadata", {}).get("kosdic", {}).get("segment_widths"):
                    yield name, index, row
                continue
            if row["kind"] == "TEXT":
                meta = row.get("metadata", {}).get("kosdic", {})
                if meta.get("mirrored") or _vertical_shx(data, row):
                    yield name, index, row
                continue
            if row["kind"] == "ARC":
                gap = abs(row["end_angle"] - row["start_angle"]) / 360
            elif row["kind"] == "ELLIPSE":
                if row.get("metadata", {}).get("kosdic", {}).get("width_insert"):
                    yield name, index, row
                    continue
                gap = abs(row["end_param"] - row["start_param"]) / math.tau
            else:
                continue
            if 0 < min(gap, 1 - gap) < 1e-11:
                yield name, index, row


def _full_ellipse_turns(text: str) -> str:
    # The writer uses 12 significant digits. Rounding 2*pi upwards makes
    # readers that wrap angles modulo 2*pi collapse a full ellipse on INSERT
    # expansion. Restore the exact endpoint only for full ELLIPSE records.
    if "AcDbEllipse" not in text:
        return text
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    ellipse = full = False
    for i in range(0, len(lines) - 1, 2):
        code, value = lines[i].strip(), lines[i + 1]
        if code == "0":
            ellipse, full = value == "ELLIPSE", False
        elif ellipse and code == "41":
            full = float(value) == 0
        elif (
            ellipse
            and code == "42"
            and full
            and math.tau < float(value) < math.tau + 1e-11
        ):
            lines[i + 1] = str(math.tau)
    return newline.join(lines)


def _cad2d_ir() -> Any:
    try:
        import cad2d_ir
    except ImportError as exc:
        raise ImportError(
            "Install ezkosdic[dxf] for DXF output or IR validation"
        ) from exc
    return cad2d_ir


def _name(raw: str, fallback: str) -> str:
    return _INVALID_NAME.sub("_", raw).strip()[:200] or fallback


def _source(source: Source, kind: str, local: bool) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "format": "kosdic",
        "model_id": source.model_id,
        "item_id": source.item_id,
        "target_id": source.target_id,
        "style_ids": list(source.style_ids),
    }
    if any(a or b for a, b in source.segment_widths):
        meta["segment_widths"] = [list(w) for w in source.segment_widths]
    if source.blanked:
        meta["blanked"] = True
    if source.text_clip:
        meta["text_clip"] = [[list(p) for p in ring] for ring in source.text_clip]
    if source.stroke_clip:
        meta["stroke_clip"] = [[list(p) for p in ring] for ring in source.stroke_clip]
    if source.callout_id is not None:
        meta.update(callout_id=source.callout_id, role=source.role)
        if not local or source.parent_placement is None:
            meta["callout_order"] = source.callout_order
    if not local or source.parent_placement is None:
        meta.update(
            sheet_id=source.sheet_id,
            view_id=source.view_id,
            view_index=source.view_index,
            placement_path=list(source.placement_path),
        )
    # IR 0.3 does not list KOSDIC in its source format enumeration.
    return {
        "format": "unknown",
        "id": str(source.entity_id),
        "kind": kind,
        "metadata": meta,
    }


def _has_shear(placement: Placement) -> bool:
    a, b, c, d, _, _ = placement.local
    return abs(a * c + b * d) > 1e-12 * math.hypot(a, b) * math.hypot(c, d)


def _insert(placement: Placement, block: str) -> dict[str, Any]:
    a, b, c, d, x, y = placement.local
    sx = math.hypot(a, b)
    if sx == 0:
        raise ValueError("Singular symbol insertion")
    sy = (a * d - b * c) / sx
    if not math.isfinite(sy) or sy == 0:
        raise ValueError("Invalid placement scale")
    return {
        "kind": "INSERT",
        "block": block,
        "insert": [x, y],
        "rotation": math.degrees(math.atan2(b, a)),
        "scale": [sx, sy],
        "transform": list(placement.local),
    }


class _Exporter:
    def __init__(self, drawing: Drawing, blocks: bool):
        self.drawing = drawing
        self.blocks = blocks
        self.issues = list(drawing.diagnostics)
        self.approximated = self.converted = 0
        self.skipped = drawing.skipped_count
        self.tables: dict[str, dict[str, Any]] = {
            "layers": {},
            "linetypes": {},
            "text_styles": {},
            "blocks": {},
        }
        self.layer_names: dict[str, str] = {}
        self.style_names: dict[str, tuple[str, bool]] = {}
        self.layer_overrides: dict[Source, str] = {}
        self.models = {m.id: m for m in drawing.definitions}
        self.buckets: dict[int | None, list[tuple[int, dict[str, Any]]]] = defaultdict(
            list
        )
        for layer in drawing.layers:
            fields = self.style(layer.style)
            fields.update(
                visible=layer.visible,
                metadata={
                    "kosdic": {
                        "id": layer.id,
                        "name": layer.name,
                        "frozen_in": list(layer.frozen_in),
                        "blocked": layer.blocked,
                    }
                },
            )
            self.tables["layers"][self.layer_name(layer.name)] = fields

    def layer_name(self, raw: str) -> str:
        if raw not in self.layer_names:
            candidate = _name(raw, "0")
            taken = {s.casefold() for s in self.layer_names.values()}
            taken.update(s.casefold() for s in self.tables["layers"])
            base = candidate
            i = 1
            while candidate.casefold() in taken:
                candidate = f"{base}_{i}"
                i += 1
            if candidate != raw:
                self.issues.append(
                    Diagnostic(
                        "renamed-layer", f"Layer {raw!r} exported as {candidate!r}"
                    )
                )
            self.layer_names[raw] = candidate
        return self.layer_names[raw]

    def style(self, s: Style) -> dict[str, Any]:
        result: dict[str, Any] = {}
        if s.color:
            color = _COLORS.get(s.color.lower(), s.color)
            if isinstance(color, int) or re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                result["color"] = color
        if s.line_width is not None and s.line_width >= 0:
            result["lineweight_mm"] = s.line_width
        if s.line_type:
            name = _name(s.line_type, "CONTINUOUS")
            if name.upper() in ("CONTINUOUS", "BYLAYER", "BYBLOCK"):
                name = name.upper()
            elif name not in self.tables["linetypes"]:
                self.tables["linetypes"][name] = {"pattern_mm": list(s.dashes)}
            result["linetype"] = name
        return result

    def source_layer(self, source: Source) -> str:
        name = self.layer_overrides.get(source) or self.layer_name(source.layer)
        self.tables["layers"].setdefault(name, {})
        return name

    def callout(self, group: Callout) -> dict[str, Any]:
        return {**asdict(group), "layer": self.source_layer(group.source)}

    def add(
        self, fields: dict[str, Any], source: Source, kind: str, style: Style
    ) -> None:
        name = self.source_layer(source)
        fields.update(self.style(style))
        fields.update(
            layer=name,
            source=_source(source, kind, self.blocks),
            visible=source.visible,
        )
        key = source.parent_placement if self.blocks else None
        self.buckets[key].append((source.order, fields))

    def text_style(self, text: Text) -> str:
        styles = self.tables["text_styles"]
        base = _name(text.style_name or "KOSDIC", "KOSDIC")
        font = PureWindowsPath(text.font).name if text.font else ""
        details = {"font": font} if font else {}
        name, idx = base, 1
        # A later font substitution can select a vertical SHX style.
        # Its writing direction is shared by every entity using that style.
        vertical = text.path == "down"
        # The DXF STYLE table is case-insensitive, even across blocks.
        while entry := self.style_names.get(name.casefold()):
            existing, stacked = entry
            if stacked == vertical and styles[existing] == details:
                return existing
            name, idx = f"{base}_{idx}", idx + 1
        self.style_names[name.casefold()] = (name, vertical)
        styles[name] = details
        return name

    def items(self, *, sheet_scales: Mapping[int, float] | None = None) -> None:
        for item in self.drawing.entities:
            notes: set[str] = set()
            if item.source.approximation:
                notes.add(item.source.approximation)
            try:
                widths = item.source.segment_widths
                if item.kind != "fill" and any(a or b for a, b in widths):
                    sheet = item.source.sheet_id
                    scale = (
                        sheet_scales.get(sheet, 1.0)
                        if sheet_scales and sheet is not None
                        else 1.0
                    )
                    frame = (
                        IDENTITY
                        if self.blocks
                        else width_frame(self.drawing, item, scale)
                    )
                    fields = wide_polyline(item.geometry, widths, frame, notes)
                else:
                    fields = geometry_fields(item.geometry, notes)
            except UnsupportedGeometry as exc:
                self.issues.append(
                    Diagnostic("export-skipped", str(exc), item.entity_id)
                )
                self.skipped += 1
                continue
            if isinstance(item.geometry, Text):
                text = item.geometry
                fields["style"] = self.text_style(text)
                fields["metadata"] = {
                    "kosdic": {
                        "name": text.name,
                        "font": text.font,
                        "style_name": text.style_name,
                        "spacing": text.spacing,
                        "path": text.path,
                        "mirrored": text.mirrored,
                        "mirror_direction": list(text.mirror_direction)
                        if text.mirror_direction is not None
                        else None,
                        "box_slant": text.box_slant,
                        "box_rotation": text.box_rotation,
                    }
                }
                if text.literal is not None:
                    fields["metadata"]["kosdic"]["literal"] = text.literal
                if text.attribute is not None:
                    fields["metadata"]["kosdic"]["attribute"] = asdict(text.attribute)
            if notes:
                fields["approximation"] = {
                    "method": "other",
                    "source_kind": item.kind,
                    "metadata": {"reasons": sorted(notes)},
                }
                self.issues.append(
                    Diagnostic(
                        "export-approximation", ". ".join(sorted(notes)), item.entity_id
                    )
                )
                self.approximated += 1
            else:
                self.converted += 1
            self.add(fields, item.source, item.kind, item.style)

    def ordered(self, bucket: int | None) -> list[dict[str, Any]]:
        rows = sorted(self.buckets.pop(bucket, ()), key=lambda r: r[0])
        return [dict(id=f"e{idx}", **row) for idx, (_, row) in enumerate(rows, 1)]

    def place(self) -> None:
        # Children are visited before parents when unwinding the placement
        # stream. Reuse a definition only for an identical resolved style
        # and geometry, so differently inherited colours survive.
        definitions = self.tables["blocks"]
        variants: dict[int, list[str]] = defaultdict(list)
        for index in reversed(range(len(self.drawing.placements))):
            placement = self.drawing.placements[index]
            model = self.models[placement.definition_id]
            items = self.ordered(index)
            if not items:
                continue
            candidates = variants[model.id]
            block = next(
                (b for b in candidates if definitions[b]["entities"] == items), None
            )
            if block is None:
                block = (
                    f"K{model.id}_{_name(model.name, 'Model')}_{len(candidates) + 1}"
                )
                candidates.append(block)
                definitions[block] = {
                    "base_point": [0.0, 0.0],
                    "entities": items,
                    "metadata": {"kosdic": {"id": model.id, "name": model.name}},
                }
            self.add(
                _insert(placement, block),
                placement.source,
                "mapped_item",
                placement.style,
            )

    def run(self, *, layout: bool = False) -> IRResult:
        drawing = self.drawing
        paper = drawing.space == "paper"
        if not layout and (
            len(drawing.sheets) > 1 or (not paper and len(drawing.views) > 1)
        ):
            raise ValueError("Select one drawing sheet and view before exporting")
        if (
            not (paper or layout)
            and drawing.views
            and any(item.source.view_index is None for item in drawing.entities)
        ):
            raise ValueError(
                "Mixed model and paper spaces. Select the model view explicitly"
            )
        roots = {view.model_id for view in drawing.views}
        if not roots:
            roots = {
                e.source.model_id
                for group in (drawing.entities, drawing.placements)
                for e in group
                if not e.source.placement_path and e.source.model_id is not None
            }
        units = {self.models[i].unit for i in roots if i in self.models}
        if paper:
            units = {s.unit for s in drawing.sheets}
        if len(units) > 1:
            raise ValueError("Cannot combine models with different length units")
        unit = next(iter(units), None)
        header: dict[str, Any] = {
            "units": unit or "unknown",
            "angle_unit": "deg",
            "coord_space": "world",
        }
        if unit in ("um", "km"):
            header.update(
                units="custom", unit_scale_to_mm={"km": 1e6, "um": 1e-3}[unit]
            )
        info = drawing.info
        source: dict[str, Any] = {
            "format": "unknown",
            "metadata": {"format": "kosdic", "container": info.container},
        }
        if paper:
            source["metadata"].update(
                space="paper",
                sheets=[asdict(s) for s in drawing.sheets],
                views=[_view_meta(v) for v in drawing.views],
            )
        if drawing.callouts:
            source["metadata"]["callouts"] = [self.callout(c) for c in drawing.callouts]
        if info.version:
            source["version"] = info.version
        if info.name:
            source["name"] = info.name
        self.items()
        if self.blocks:
            self.place()
        document = {
            "format": "cad2d-ir",
            "version": IR_VERSION,
            "source": source,
            "header": header,
            "tables": self.tables,
            "entities": self.ordered(None),
        }
        return IRResult(
            document,
            tuple(self.issues),
            Statistics(
                self.converted,
                self.approximated,
                self.skipped,
                drawing.hidden_count,
                drawing.clipped_count,
                drawing.outside_count,
            ),
        )


def _view_meta(view: Any) -> dict[str, Any]:
    row = asdict(view)
    row.pop("aperture", None)
    # dataclasses.asdict omits the ClassVar identifying each geometry.
    for raw, segment in zip(row["boundary"], view.boundary):
        raw["geometry"]["kind"] = segment.geometry.kind
    return row


def export_ir(
    doc: Document,
    *,
    sheet_id: int | None = None,
    view_id: int | None = None,
    preserve_blocks: bool = True,
    space: Literal["model", "paper", "layout"] = "model",
    clip: bool = True,
    clip_tolerance: float | None = None,
    stroke_mode: StrokeMode = "mask",
    font_map: Mapping[str, str] | None = None,
    validate: bool = True,
) -> IRResult:
    """Export a model selection, flattened sheet or native paper layouts."""
    if stroke_mode not in ("centerline", "mask", "outline"):
        raise ValueError("stroke_mode must be 'centerline', 'mask' or 'outline'")
    if stroke_mode == "outline" and space != "paper":
        raise ValueError("Stroke outlines require paper space")
    if space == "paper":
        drawing = doc.to_paper(
            sheet_id=sheet_id,
            view_id=view_id,
            clip=clip,
            clip_tolerance=clip_tolerance,
            stroke_mode=stroke_mode,
        )
        result = _Exporter(drawing, False).run()
    elif space in ("model", "layout"):
        layout = space == "layout"
        data = doc._native.drawing(
            sheet_id,
            view_id,
            False,
            preserve_blocks,
            layout=layout,
            clip=clip,
            clip_tolerance=clip_tolerance,
        )
        drawing = Drawing._from_native(data, doc.info)
        if preserve_blocks and any(_has_shear(p) for p in drawing.placements):
            # A DXF INSERT cannot express shear.
            affected = next(p.id for p in drawing.placements if _has_shear(p))
            data = doc._native.drawing(
                sheet_id,
                view_id,
                False,
                False,
                layout=layout,
                clip=clip,
                clip_tolerance=clip_tolerance,
            )
            drawing = Drawing._from_native(data, doc.info)
            issue = Diagnostic(
                "flattened-blocks",
                "Flattened the selection because a placement requires shear",
                affected,
            )
            drawing = replace(drawing, diagnostics=(*drawing.diagnostics, issue))
            preserve_blocks = False
        if layout:
            from ._layouts import build_layouts

            result = build_layouts(
                doc,
                drawing,
                sheet_id,
                view_id,
                preserve_blocks,
                clip,
                clip_tolerance,
                stroke_mode,
            )
        else:
            result = _Exporter(drawing, preserve_blocks).run()
    else:
        raise ValueError("space must be 'model', 'paper' or 'layout'")
    fonts = font_map_keys(font_map)
    for style in result.document["tables"]["text_styles"].values():
        font = style.get("font", "")
        mapped = substitute(font, fonts)
        style.update(dxf_fonts(mapped or font, explicit=bool(mapped)))
    if validate:
        _cad2d_ir().validate_ir(result.document)
    return result


def export_dxf(
    doc: Document,
    *,
    sheet_id: int | None = None,
    view_id: int | None = None,
    preserve_blocks: bool = True,
    space: Literal["model", "paper", "layout"] = "model",
    clip: bool = True,
    clip_tolerance: float | None = None,
    stroke_mode: StrokeMode = "mask",
    font_map: Mapping[str, str] | None = None,
    native_annotations: bool = False,
) -> DXFResult:
    """Encode a validated drawing using the optional CAD 2D IR writer."""
    result = export_ir(
        doc,
        sheet_id=sheet_id,
        view_id=view_id,
        preserve_blocks=preserve_blocks,
        validate=False,
        space=space,
        clip=clip,
        clip_tolerance=clip_tolerance,
        stroke_mode=stroke_mode,
        font_map=font_map,
    )
    return result.to_dxf(native_annotations=native_annotations)
