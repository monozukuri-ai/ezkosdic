"""Placed 2D geometry in source length units, with angles in radians."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, ClassVar, TypeAlias

from .document import Diagnostic, Info

XY: TypeAlias = tuple[float, float]
Affine: TypeAlias = tuple[float, float, float, float, float, float]


@dataclass(frozen=True)
class Style:
    color: str | None
    line_type: str | None
    line_width: float | None
    dashes: tuple[float, ...]
    text_style_id: int | None
    fill_pattern: str | None
    hatch_ids: tuple[int, ...]
    by_layer: tuple[str, ...]

    @classmethod
    def _from_native(cls, row: dict[str, Any]) -> Style:
        row["dashes"] = tuple(row["dashes"])
        row["by_layer"] = tuple(row["by_layer"])
        row["hatch_ids"] = tuple(row["hatch_ids"])
        return cls(**row)


@dataclass(frozen=True)
class Layer:
    id: int
    name: str
    visible: bool
    blocked: bool
    on_in_all_views: bool
    frozen_in: tuple[int, ...]
    style: Style


@dataclass(frozen=True)
class Sheet:
    id: int
    name: str
    size: XY | None
    frame: Affine | None = field(default=None, compare=False)
    unit: str | None = field(default=None, compare=False)
    number: str | None = None
    revision: str | None = None


@dataclass(frozen=True)
class View:
    sheet_id: int
    id: int
    image_id: int
    model_id: int
    camera_id: int
    clip_id: int | None
    model_to_paper: Affine | None
    mapping_id: int
    name: str
    visible: bool
    window_clip: bool
    window: tuple[XY, ...] | None
    boundary: tuple[Segment, ...]
    clip_valid: bool
    shared_frame: bool
    aperture: tuple[tuple[Segment, ...], ...] | None

    @classmethod
    def _from_native(cls, row: dict[str, Any]) -> View:
        row["boundary"] = tuple(_segment(s) for s in row["boundary"])
        if row["aperture"] is not None:
            row["aperture"] = tuple(
                tuple(_segment(s) for s in loop) for loop in row["aperture"]
            )
        if row["window"] is not None:
            row["window"] = tuple(row["window"])
        return cls(**row)


@dataclass(frozen=True)
class Model:
    id: int
    name: str
    item_ids: tuple[int, ...]
    unit: str | None


@dataclass(frozen=True)
class Source:
    order: int
    parent_placement: int | None
    sheet_id: int | None
    view_id: int | None
    view_index: int | None
    model_id: int | None
    placement_path: tuple[int, ...]
    item_id: int
    target_id: int
    entity_id: int
    layer: str
    visible: bool
    style_ids: tuple[int, ...]
    callout_id: int | None = None
    callout_order: int | None = None
    role: str | None = None
    approximation: str | None = None
    # Source units. Clipped edges interpolate widths at their new endpoints.
    segment_widths: tuple[tuple[float, float], ...] = ()
    blanked: bool = False
    # Exterior polygons in the paper coordinates of this occurrence.
    text_clip: tuple[tuple[XY, ...], ...] = ()
    stroke_clip: tuple[tuple[XY, ...], ...] = ()

    @classmethod
    def _from_native(cls, row: dict[str, Any]) -> Source:
        row["style_ids"] = tuple(row["style_ids"])
        row["segment_widths"] = tuple(map(tuple, row.get("segment_widths", ())))
        for key in ("text_clip", "stroke_clip"):
            row[key] = tuple(tuple(map(tuple, ring)) for ring in row.get(key, ()))
        row["placement_path"] = tuple(row["placement_path"])
        return cls(**row)


@dataclass(frozen=True)
class AnnotationPart:
    id: int
    role: str
    enabled: bool
    annotated_curve: int | None
    symbol: str | None
    text: str | None
    transform: Affine | None
    flags: tuple[bool, ...]
    text_role: str | None
    end_role: str | None


@dataclass(frozen=True)
class Measurement:
    """Declared quantity and tolerance in the original unit, even after placement."""

    id: int
    characteristic_id: int | None
    value: float
    unit_id: int
    lower: float | None
    upper: float | None
    reference_points: tuple[XY, ...]
    direction: XY | None


@dataclass(frozen=True)
class Callout:
    """A placed dimension or leader. Displayed text can override the stored value."""

    kind: str
    source: Source
    related_ids: tuple[int, ...]
    parts: tuple[AnnotationPart, ...]
    measurements: tuple[Measurement, ...]

    @property
    def id(self) -> int:
        return self.source.entity_id

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(p.text for p in self.parts if p.text is not None)

    @classmethod
    def _from_native(cls, row: dict[str, Any]) -> Callout:
        for p in row["parts"]:
            p["flags"] = tuple(p["flags"])
        for m in row["measurements"]:
            m["reference_points"] = tuple(m["reference_points"])
        return cls(
            row["kind"],
            Source._from_native(row["source"]),
            tuple(row["related_ids"]),
            tuple(AnnotationPart(**p) for p in row["parts"]),
            tuple(Measurement(**m) for m in row["measurements"]),
        )


@dataclass(frozen=True)
class Placement:
    id: int
    definition_id: int
    map_id: int
    target_id: int
    source: Source
    style: Style
    local: Affine
    transform: Affine


@dataclass(frozen=True)
class Point:
    kind: ClassVar[str] = "point"
    position: XY


@dataclass(frozen=True)
class Line:
    kind: ClassVar[str] = "line"
    start: XY
    end: XY


@dataclass(frozen=True)
class Polyline:
    kind: ClassVar[str] = "polyline"
    points: tuple[XY, ...]
    closed: bool


@dataclass(frozen=True)
class Circle:
    kind: ClassVar[str] = "circle"
    center: XY
    radius: float


@dataclass(frozen=True)
class Arc:
    """Signed sweep. Positive is counterclockwise, negative is clockwise."""

    kind: ClassVar[str] = "arc"
    center: XY
    radius: float
    start_angle: float
    sweep: float

    @property
    def end_angle(self) -> float:
        return self.start_angle + self.sweep


@dataclass(frozen=True)
class Ellipse:
    """The point at t is center + axis_x*cos(t) + axis_y*sin(t)."""

    kind: ClassVar[str] = "ellipse"
    center: XY
    axis_x: XY
    axis_y: XY
    start_param: float
    sweep: float


@dataclass(frozen=True)
class Bezier:
    kind: ClassVar[str] = "bezier"
    degree: int
    control_points: tuple[XY, ...]


@dataclass(frozen=True)
class TextAttribute:
    """Tag, prompt and display flags of an Attribute_text_string."""

    tag: str
    prompt: str
    visible: bool
    constant: bool


@dataclass(frozen=True)
class Text:
    """Placed text, including the attribute value of this insertion.

    If an insertion changes the label, literal retains the original string.
    Rotation, slant and mirror parity include the placement transform. The
    box angles and mirror direction retain the source style parameters.
    """

    kind: ClassVar[str] = "text"
    text: str
    name: str
    insert: XY
    height: float
    width_factor: float
    rotation: float
    slant: float
    spacing: float | None
    alignment: str
    path: str
    font: str | None
    style_name: str | None
    extent: XY | None
    mirrored: bool
    mirror_direction: XY | None
    transform: Affine
    attribute: TextAttribute | None = None
    box_slant: float = 0.0
    box_rotation: float = 0.0
    literal: str | None = None


Curve: TypeAlias = Line | Polyline | Circle | Arc | Ellipse | Bezier


@dataclass(frozen=True)
class Segment:
    id: int
    geometry: Curve


@dataclass(frozen=True)
class HatchLine:
    id: int
    angle: float
    origin: XY
    base: XY
    offset: XY
    dashes: tuple[float, ...]
    color: str | None
    width: float | None


@dataclass(frozen=True)
class Fill:
    kind: ClassVar[str] = "fill"
    loops: tuple[tuple[Segment, ...], ...]
    pattern: str | None
    pattern_lines: tuple[HatchLine, ...]
    closed: bool
    reordered_loops: int

    @property
    def solid(self) -> bool:
        return self.pattern is None


Geometry: TypeAlias = Curve | Point | Text | Fill
_TYPES = {
    t.kind: t for t in (Point, Line, Polyline, Circle, Arc, Ellipse, Bezier, Text, Fill)
}


def _segment(row: dict[str, Any]) -> Segment:
    curve = _geometry(row["geometry"])
    if not isinstance(curve, Curve):
        raise TypeError("Unexpected fill boundary type")
    return Segment(row["id"], curve)


def _geometry(row: dict[str, Any]) -> Geometry:
    kind = row.pop("kind")
    if kind == "polyline":
        row["points"] = tuple(row["points"])
    elif kind == "bezier":
        row["control_points"] = tuple(row["control_points"])
    elif kind == "text" and row.get("attribute") is not None:
        row["attribute"] = TextAttribute(**row["attribute"])
    elif kind == "fill":
        for line in row["pattern_lines"]:
            line["dashes"] = tuple(line["dashes"])
        row["pattern_lines"] = tuple(HatchLine(**line) for line in row["pattern_lines"])
        row["loops"] = tuple(tuple(_segment(s) for s in loop) for loop in row["loops"])
    return _TYPES[kind](**row)


@dataclass(frozen=True)
class DrawingEntity:
    source: Source
    style: Style
    geometry: Geometry

    @property
    def kind(self) -> str:
        return self.geometry.kind

    @property
    def layer(self) -> str:
        return self.source.layer

    @property
    def entity_id(self) -> int:
        return self.source.entity_id

    @property
    def visible(self) -> bool:
        return self.source.visible


@dataclass(frozen=True)
class Drawing:
    """Geometry grouped by sheet, view and source placement path."""

    info: Info
    space: str
    clipped_count: int
    outside_count: int
    sheets: tuple[Sheet, ...]
    views: tuple[View, ...]
    definitions: tuple[Model, ...]
    placements: tuple[Placement, ...]
    layers: tuple[Layer, ...]
    entities: tuple[DrawingEntity, ...]
    callouts: tuple[Callout, ...]
    diagnostics: tuple[Diagnostic, ...]
    normalized_closures: int
    hidden_count: int
    skipped_count: int

    def of_kind(self, name: str) -> Iterator[DrawingEntity]:
        """Iterate the placed instances of a geometry type in drawing order."""
        kind = name.lower()
        return (e for e in self.entities if e.kind == kind)

    @classmethod
    def _from_native(cls, data: dict[str, Any], info: Info) -> Drawing:
        for row in data["layers"]:
            row["style"] = Style._from_native(row["style"])
            row["frozen_in"] = tuple(row["frozen_in"])
        for row in data["definitions"]:
            row["item_ids"] = tuple(row["item_ids"])
        for row in data["placements"]:
            row["source"] = Source._from_native(row["source"])
            row["style"] = Style._from_native(row["style"])
        return cls(
            info=info,
            space=data["space"],
            clipped_count=data["clipped_count"],
            outside_count=data["outside_count"],
            callouts=tuple(Callout._from_native(r) for r in data["callouts"]),
            sheets=tuple(Sheet(**r) for r in data["sheets"]),
            views=tuple(View._from_native(r) for r in data["views"]),
            definitions=tuple(Model(**r) for r in data["definitions"]),
            placements=tuple(Placement(**r) for r in data["placements"]),
            layers=tuple(Layer(**r) for r in data["layers"]),
            entities=tuple(
                DrawingEntity(
                    Source._from_native(r["source"]),
                    Style._from_native(r["style"]),
                    _geometry(r["geometry"]),
                )
                for r in data["entities"]
            ),
            diagnostics=info.diagnostics
            + tuple(Diagnostic(**r) for r in data["diagnostics"]),
            normalized_closures=data["normalized_closures"],
            hidden_count=data["hidden_count"],
            skipped_count=data["skipped_count"],
        )
