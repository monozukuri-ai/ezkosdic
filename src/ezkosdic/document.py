"""Typed, lazy access to the Rust document and its Part 21 records."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import Enum
from os import PathLike
from pathlib import Path
from typing import TYPE_CHECKING, Any
from typing import Literal as TypingLiteral

from . import _core

if TYPE_CHECKING:
    from ._fonts import ViewerFont
    from ._shx import ShxFonts
    from .drawing import Drawing
    from .export import DXFResult, IRResult

ParseError = _core.ParseError
StrokeMode = TypingLiteral["centerline", "mask", "outline"]


@dataclass(frozen=True)
class Diagnostic:
    code: str
    message: str
    entity_id: int | None = None
    offset: int | None = None


@dataclass(frozen=True)
class Field:
    """An ordered management field. The preview payload stays in the header."""

    group: str | None
    record: str
    key: str
    value: str | None
    sequence: str | None
    user_id: str | None


@dataclass(frozen=True)
class Info:
    container: str
    member: str | None
    stp_size: int
    trailer_size: int
    trailer_matches: bool | None
    schema: str
    version: str | None
    library_version: str | None
    name: str | None
    timestamp: str | None
    originating_system: str | None
    encoding: str
    metadata: tuple[Field, ...]
    has_preview: bool
    preview_size: tuple[int, int] | None
    checked: str
    entity_count: int | None
    complex_count: int | None
    reference_count: int | None
    record_counts: dict[str, int]
    diagnostics: tuple[Diagnostic, ...]

    @classmethod
    def _from_native(cls, data: dict[str, Any]) -> Info:
        data["metadata"] = tuple(Field(**v) for v in data["metadata"])
        data["diagnostics"] = tuple(Diagnostic(**v) for v in data["diagnostics"])
        return cls(**data)


@dataclass(frozen=True)
class Reference:
    id: int


@dataclass(frozen=True)
class Enumeration:
    value: str


class Marker(Enum):
    UNSET = "$"
    DERIVED = "*"


@dataclass(frozen=True)
class Literal:
    """Uninterpreted binary or extension token, including its delimiters."""

    kind: str
    text: str


@dataclass(frozen=True)
class Record:
    name: str
    parameters: tuple[Any, ...]

    @classmethod
    def _from_native(cls, row: dict[str, Any]) -> Record:
        return cls(row["name"], tuple(_value(p) for p in row["parameters"]))


def _value(obj: dict[str, Any] | str) -> Any:
    if isinstance(obj, str):
        return Marker[obj.upper()]
    ((key, value),) = obj.items()
    if key == "reference":
        return Reference(value)
    if key == "enumeration":
        return Enumeration(value)
    if key == "typed":
        return Record._from_native(value)
    if key == "list":
        return tuple(_value(p) for p in value)
    if key in ("binary", "other"):
        return Literal(key, value)
    return value


@dataclass(frozen=True)
class Entity:
    """One #id. start and end are half-open offsets into the expanded STP."""

    id: int
    complex: bool
    records: tuple[Record, ...]
    start: int
    end: int
    references: tuple[int, ...]
    referenced_by: tuple[int, ...]

    def record(self, name: str) -> Record | None:
        """Return a particular component of a simple or complex instance."""
        name = name.upper()
        return next((r for r in self.records if r.name == name), None)


class Document:
    """Keep the exchange in Rust and materialize Python records on demand."""

    def __init__(self, native: _core.NativeDocument):
        self._native = native
        self.info = Info._from_native(native.info())

    @property
    def diagnostics(self) -> tuple[Diagnostic, ...]:
        return self.info.diagnostics

    @property
    def header(self) -> tuple[Record, ...]:
        return tuple(Record._from_native(r) for r in self._native.header())

    def __len__(self) -> int:
        return self.info.entity_count or 0

    def ids(self, name: str | None = None) -> tuple[int, ...]:
        """Instance ids in file order, optionally limited to a record type."""
        return tuple(self._native.ids(name))

    def entity(self, entity_id: int) -> Entity:
        """Read one entity, raising KeyError for an undefined id."""
        if entity_id < 0 or entity_id >= 1 << 64:
            raise KeyError(entity_id)
        row = self._native.entity(entity_id)
        row["records"] = tuple(Record._from_native(r) for r in row["records"])
        row["references"] = tuple(row["references"])
        row["referenced_by"] = tuple(row["referenced_by"])
        return Entity(**row)

    def entities(self, name: str | None = None) -> Iterator[Entity]:
        for entity_id in self.ids(name):
            yield self.entity(entity_id)

    def raw_entity(self, entity_id: int) -> bytes:
        """The original #id=...; including physical line breaks."""
        return self._native.raw_entity(entity_id)

    @property
    def stp_bytes(self) -> bytes:
        """A copy of the unmodified, expanded Part 21 bytes."""
        return self._native.stp()

    @property
    def trailer(self) -> bytes:
        return self._native.trailer()

    def preview_png(self) -> bytes | None:
        """Embedded thumbnail, or None if absent, disabled or invalid."""
        return self._native.preview_png()

    def to_drawing(
        self,
        *,
        sheet_id: int | None = None,
        view_id: int | None = None,
        include_hidden: bool = False,
        space: TypingLiteral["model", "paper"] = "model",
        clip: bool = True,
        clip_tolerance: float | None = None,
        stroke_mode: StrokeMode = "centerline",
    ) -> Drawing:
        """Resolve model geometry, or place all images and notes in sheet coordinates.

        Camera clipping applies in paper space. A view id selects all its
        placements and excludes unrelated sheets and sheet-only items.
        Use stroke_mode="mask" to retain wide strokes with source.stroke_clip
        or "outline" to draw solid widths as filled contours on paper.
        Angles remain in radians.
        """
        from .drawing import Drawing

        if space not in ("model", "paper"):
            raise ValueError("space must be 'model' or 'paper'")
        return Drawing._from_native(
            self._native.drawing(
                sheet_id,
                view_id,
                include_hidden,
                False,
                space == "paper",
                clip,
                clip_tolerance,
                stroke_mode=stroke_mode,
            ),
            self.info,
        )

    def to_paper(
        self,
        *,
        sheet_id: int | None = None,
        view_id: int | None = None,
        include_hidden: bool = False,
        clip: bool = True,
        clip_tolerance: float | None = None,
        stroke_mode: StrokeMode = "centerline",
    ) -> Drawing:
        """Place sheet annotations and views relative to each sheet's lower left."""
        return self.to_drawing(
            sheet_id=sheet_id,
            view_id=view_id,
            include_hidden=include_hidden,
            space="paper",
            clip=clip,
            clip_tolerance=clip_tolerance,
            stroke_mode=stroke_mode,
        )

    def to_svg(
        self,
        *,
        sheet_id: int | None = None,
        view_id: int | None = None,
        clip: bool = True,
        font_map: Mapping[str, str] | None = None,
        shx_fonts: ShxFonts = (),
        viewer_text: bool = False,
        viewer_size: tuple[int, int] | None = None,
        viewer_font: ViewerFont | None = None,
        preview_window: bool = False,
        preview_fit: bool = False,
    ) -> str:
        """Render one sheet with live text or optional KOSDIC SHX strokes.

        font_map selects local CSS families by source font name. shx_fonts
        accepts one font path or a sequence of Latin and Korean font paths.
        A mapped label or one with missing stroke glyphs stays live text.
        viewer_text uses the KOSDIC Viewer's approximate TrueType layout
        for rightward live labels, including any SHX fallbacks.
        viewer_size=(width, height) fits the sheet to a black viewer
        window in pixels, including viewer labels and one-pixel strokes.
        With viewer_size, viewer_font selects an outline file or a
        (path, zero-based face index) pair for a font collection.
        preview_window uses the KOSCAD !DP rectangle and the thumbnail
        dimensions if available. It is independent of the bitmap content.
        preview_fit implies preview_window and uses an available thumbnail
        to estimate display parameters for vector output (preview extra).
        """
        from ._svg import render

        # Mask whole curves, strokes and glyphs together in the SVG renderer.
        if viewer_size is None:
            drawing = self.to_paper(sheet_id=sheet_id, view_id=view_id, clip=False)
        else:
            from .drawing import Drawing

            drawing = Drawing._from_native(
                self._native.viewer_drawing(sheet_id, view_id), self.info
            )
        return render(
            drawing,
            clip=clip,
            font_map=font_map,
            shx_fonts=shx_fonts,
            viewer_text=viewer_text,
            viewer_size=viewer_size,
            viewer_font=viewer_font,
            preview_window=preview_window or preview_fit,
            preview_png=self.preview_png() if preview_fit else None,
        )

    def write_svg(
        self,
        path: str | PathLike[str],
        *,
        sheet_id: int | None = None,
        view_id: int | None = None,
        clip: bool = True,
        font_map: Mapping[str, str] | None = None,
        shx_fonts: ShxFonts = (),
        viewer_text: bool = False,
        viewer_size: tuple[int, int] | None = None,
        viewer_font: ViewerFont | None = None,
        preview_window: bool = False,
        preview_fit: bool = False,
    ) -> None:
        """Write a stand-alone UTF-8 sheet preview."""
        if shx_fonts:
            from ._shx import check_output

            check_output(Path(path), shx_fonts)
        if viewer_font is not None:
            from ._fonts import check_viewer_output

            check_viewer_output(Path(path), viewer_font)
        source = self.to_svg(
            sheet_id=sheet_id,
            view_id=view_id,
            clip=clip,
            font_map=font_map,
            shx_fonts=shx_fonts,
            viewer_text=viewer_text,
            viewer_size=viewer_size,
            viewer_font=viewer_font,
            preview_window=preview_window,
            preview_fit=preview_fit,
        )
        Path(path).write_text(source, encoding="utf-8")

    def to_ir(
        self,
        *,
        sheet_id: int | None = None,
        view_id: int | None = None,
        preserve_blocks: bool = True,
        space: TypingLiteral["model", "paper", "layout"] = "model",
        clip: bool = True,
        font_map: Mapping[str, str] | None = None,
        clip_tolerance: float | None = None,
        stroke_mode: StrokeMode = "mask",
        validate: bool = True,
    ) -> IRResult:
        """Export one selection to CAD 2D IR with conversion diagnostics."""
        from .export import export_ir

        return export_ir(
            self,
            sheet_id=sheet_id,
            view_id=view_id,
            preserve_blocks=preserve_blocks,
            validate=validate,
            space=space,
            clip=clip,
            clip_tolerance=clip_tolerance,
            stroke_mode=stroke_mode,
            font_map=font_map,
        )

    def to_dxf(
        self,
        *,
        sheet_id: int | None = None,
        view_id: int | None = None,
        preserve_blocks: bool = True,
        space: TypingLiteral["model", "paper", "layout"] = "model",
        clip: bool = True,
        font_map: Mapping[str, str] | None = None,
        clip_tolerance: float | None = None,
        stroke_mode: StrokeMode = "mask",
        native_annotations: bool = False,
    ) -> DXFResult:
        """Return DXF bytes, conversion diagnostics and writer warnings."""
        from .export import export_dxf

        return export_dxf(
            self,
            sheet_id=sheet_id,
            view_id=view_id,
            preserve_blocks=preserve_blocks,
            space=space,
            clip=clip,
            clip_tolerance=clip_tolerance,
            stroke_mode=stroke_mode,
            font_map=font_map,
            native_annotations=native_annotations,
        )

    def write_dxf(
        self,
        path: str | PathLike[str],
        *,
        sheet_id: int | None = None,
        view_id: int | None = None,
        preserve_blocks: bool = True,
        space: TypingLiteral["model", "paper", "layout"] = "model",
        clip: bool = True,
        font_map: Mapping[str, str] | None = None,
        clip_tolerance: float | None = None,
        stroke_mode: StrokeMode = "mask",
        native_annotations: bool = False,
    ) -> DXFResult:
        """Write a DXF after conversion succeeds and return the same result."""
        result = self.to_dxf(
            sheet_id=sheet_id,
            view_id=view_id,
            preserve_blocks=preserve_blocks,
            space=space,
            clip=clip,
            clip_tolerance=clip_tolerance,
            stroke_mode=stroke_mode,
            font_map=font_map,
            native_annotations=native_annotations,
        )
        Path(path).write_bytes(result.data)
        return result


def _read(path: str | PathLike[str]) -> bytes:
    with Path(path).open("rb") as stream:
        data = stream.read(_core.MAX_FILE_BYTES + 1)
    if len(data) > _core.MAX_FILE_BYTES:
        raise ParseError("limit exceeded: input size")
    return data


def inspect(
    source: str | PathLike[str] | bytes,
    *,
    strict: bool = True,
    preview: bool = False,
    encoding: str = "auto",
) -> Info:
    """Check only the container and HEADER. Bytes are treated as content."""
    data = source if isinstance(source, bytes) else _read(source)
    return Info._from_native(_core.inspect_bytes(data, strict, preview, encoding))


def loads(
    data: bytes,
    *,
    strict: bool = True,
    preview: bool = True,
    encoding: str = "auto",
) -> Document:
    """Parse bytes. strict=False retains dangling references with diagnostics."""
    return Document(_core.parse_bytes(data, strict, preview, encoding))


def readfile(
    path: str | PathLike[str],
    *,
    strict: bool = True,
    preview: bool = True,
    encoding: str = "auto",
) -> Document:
    """Read a KOSDIC file. The extension does not determine its format."""
    return loads(_read(path), strict=strict, preview=preview, encoding=encoding)
