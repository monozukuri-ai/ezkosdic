# ezkosdic

Read Korean KOSDIC construction drawings in Python or Rust. Inspect a KOS
cabinet or a plain STEP Part 21 file, follow references back to their source
bytes, and extract placed 2D geometry. Render an annotated sheet as
SVG or export the model and paper layouts to CAD 2D IR and DXF.

This is an alpha reader. Real-world checks cover KOSDIC 1.1 symbol files,
including linear dimensions. Leaders, nonrectangular masks and multiple
sheets are tested with authored examples. Production 1.2 drawings and
end-to-end plot fidelity still need independent validation.

## Install from a checkout

Use Python 3.10 or newer and Rust 1.88 or newer to build the extension.
The base reader has no Python runtime dependencies.

```sh
python -m pip install .
```

For IR validation and DXF output, install the optional dependencies.

```sh
python -m pip install '.[dxf]'
```

## Read a drawing

The [small plate example](examples/plate.stp) is a hand-authored test file
with two insertions of the same hole, an outline, Korean text and a fill.

```python
import ezkosdic

path = "examples/plate.stp"
info = ezkosdic.inspect(path)
print(info.container, info.schema, info.version, info.checked)

doc = ezkosdic.readfile(path)
drawing = doc.to_drawing()
for item in drawing.of_kind("circle"):
    print(item.entity_id, item.source.placement_path, item.geometry.center)
# 37 (48,) (15.0, 40.0)
# 37 (49,) (105.0, 40.0)

for issue in drawing.diagnostics:
    print(issue.code, issue.entity_id, issue.message)
```

- `inspect(path_or_bytes)` checks the container and header. For a cabinet,
  it decompresses the member in memory. `info.checked` is `"header"`.
- `readfile(path)` and `loads(data)` parse DATA and check the reference graph.
  `ParseError` reports corrupt input, other schemas and missing references.
  Use `strict=False` to retain unresolved references with diagnostics.
  `info.checked` is `"partial"` when references are missing.
- `doc.header` retains the header records. `doc.info.metadata` preserves
  field order, group names and duplicates. `doc.info.version` reports the
  declared standard version separately from `library_version`.
- `doc.ids("POLYLINE")` and `doc.entities()` follow file order.
  `doc.entity(33).references` is `(1, 30, 31, 32, 1)` in the example.
  A complex entity has several `records`. `doc.raw_entity(33)` returns
  the original bytes at `[start:end]` in `doc.stp_bytes`.
- Strings support STEP escapes, UTF-8 and CP949. Select `encoding="utf-8"`
  or `"cp949"` for ambiguous input. The default is `"auto"`.
- `doc.preview_png()` returns an embedded thumbnail when available.
  Use `preview=False` to skip image decoding. An invalid thumbnail produces
  a diagnostic and leaves the vector data available.

## Annotated sheets

The [two-view example](examples/layout.stp) places one plate on a
210 × 148 mm sheet. The main view has two linear dimensions and a leader.
The detail shows the right bore at 2.5× inside a circular boundary. The
dimensions layer is frozen in the detail only.

![Plate, dimensions and a circular detail on a sheet](examples/layout.svg)

```python
import ezkosdic

doc = ezkosdic.readfile("examples/layout.stp")
sheet = doc.to_paper(sheet_id=80)
for view in sheet.views:
    print(view.id, view.mapping_id, view.model_to_paper)
for group in sheet.callouts:
    print(group.kind, group.labels, [m.value for m in group.measurements])
# linear ('60',) [60.0]
# linear ('90',) [90.0]
# leader ('2x R6',) []

doc.write_svg("assembly.svg", sheet_id=80)
result = doc.write_dxf("assembly.dxf", space="layout", native_annotations=True)
print(result.statistics)
for issue in result.diagnostics:
    print(issue.code, issue.entity_id, issue.message)
```

Choose the coordinate space that matches how you will use the drawing.

| Space | Python | Output |
| --- | --- | --- |
| `model` (default) | `doc.to_drawing(view_id=10)` | Original model coordinates, including nested placements. No camera cuts. Select one view for model IR or DXF when a document mixes spaces. |
| `paper` | `doc.to_paper(sheet_id=80)` | Sheet-local geometry with the views placed, scaled, rotated and clipped. `doc.to_dxf(space="paper")` flattens one sheet into DXF model space. |
| `layout` | `doc.to_ir(space="layout")` | One model per distinct root plus named paper tabs. `doc.to_dxf(space="layout")` writes DXF layouts, actual viewports, frozen layers and non-plotting clip paths. |

`to_paper()` is shorthand for `to_drawing(space="paper")`. Extract several
sheets at once or select a single sheet for SVG or flattened DXF. Use
`view_id` to keep only sheets containing that view and omit sheet-only
entities. `source.view_index` distinguishes repeated placements
of the same view. `doc.to_svg()` returns a standalone string with live
text and viewport masks. SVG needs a positive sheet size and no DXF extra.

In SVG previews, explicit symbol strokes follow the insertion scale.
Nonuniform scales use the geometric mean of the two scale factors.
Layer widths and dash lengths stay independent of symbol scale. Simple
dashes restart at polyline corners. Zero-weight solid curves use a
one-pixel hairline. In browsers, solid strokes thinner than 1/8 CSS pixel
also use a screen-only hairline. Printing keeps the explicit stroke width.
Sheets smaller than one CSS pixel on either axis fit the browser window
on screen while keeping their physical print dimensions. For nearly
one-dimensional hairline symbols, SVG can rescale the viewBox and drawing
together to keep the line visible. SVG draws arcs with sweeps up to
`1e-7` radians as chords to avoid spurious loops at nearly coincident
endpoints. The drawing and DXF retain the arc parameters.

### Fonts and text placement

SVG keeps text selectable by default. Korean fallbacks include Dotum,
Noto Sans CJK KR and Malgun Gothic. Serif and fixed-width faces have
separate fallback lists. DXF stores the collection file and
the face together, for example `gulim.ttc` and
[Dotum](https://learn.microsoft.com/en-us/typography/font-list/dotum).
The source font stays available as `Text.font`.

Use `font_map` to select a local CSS family for SVG or a font file name
for IR and DXF. Keys match the source file name, then the stem, ignoring
case and directories. `*` matches any remaining font.

```python
import ezkosdic

doc = ezkosdic.readfile("examples/layout.stp")
doc.write_svg("sheet.svg", font_map={"Dotum.ttf": "Noto Sans CJK KR"})
doc.write_dxf("sheet.dxf", space="layout", font_map={"Dotum": "malgun.ttf"})
```

To approximate the TrueType layout in KOSDIC Viewer 1.3.001, use
`doc.write_svg("viewer.svg", viewer_text=True)`. Rightward single-line
labels stay selectable. The renderer uses the font's natural advances,
the character width factor and an em size of 1.4 times the box height.
It ignores the declared extent and spacing for these labels. The end
bearing is estimated, so large lettering and substitute fonts can
still differ. This option leaves SHX paths unchanged.

For vector lettering, install `python -m pip install '.[shx]'` or use
the `dxf` extra. Supply your own KOSDIC Latin and Korean SHX files.
The single-stroke pair is `KOSDICES.shx` and `KOSDICHS.shx`. The
double-stroke pair is `KOSDICED.shx` and `KOSDICHD.shx`.

```python
doc = ezkosdic.readfile("examples/plate.stp")
doc.write_svg("strokes.svg", shx_fonts=["KOSDICES.shx", "KOSDICHS.shx"])
doc.write_dxf("strokes.dxf", font_map={"Standard": "KOSDICES.shx"})
```

SVG embeds the used stroke paths and keeps the label as its accessible
name. A missing glyph, missing vertical metrics or an explicit `font_map`
entry keeps the whole label as live text. No fonts ship with the reader.
Only the paths passed to `shx_fonts` are opened.

The SHX option accepts one Latin shapes 1.0 file and one CP949 Korean
BIGFONT, up to 8 MiB each. Glyphs use their own advances and vertical
instructions. Alignment excludes the final pen-up move. Nested
sub-shapes are unsupported.

SVG follows the declared right, left, down or up path. Vertical Latin
and Korean labels keep their glyphs upright. DXF references both files
when you select either file of a KOSDIC pair. Downward labels use
a separate [vertical SHX style](https://help.autodesk.com/cloudhelp/2024/ENU/AutoCAD-DXF/files/GUID-EF68AF7C-13EF-45A1-8175-ED6CE66C8FC9.htm).
IR retains the original path in metadata. Leftward and upward paths
and vertical TrueType labels export as horizontal DXF text with a
diagnostic.

`Text.rotation` follows the placement direction. `Text.slant` includes
shear from nonuniform scaling, and `Text.mirrored` records reflection
across the resulting baseline. The style's `box_rotation`, `box_slant`
and `mirror_direction` are retained separately. IR stores reflection
in metadata and ezkosdic restores it when writing DXF.

For attribute text, `Text.text` holds the value for this insertion.
`Text.literal` keeps the original string when it differs. `Text.attribute`
holds the tag, prompt, visibility and constant flags. Repeated values
for a tag follow occurrence order. Use `include_hidden=True` to inspect
hidden values. The original name and extent stay in `Text.name` and
`Text.extent`.

For `COMPOSITE_TEXT` and `COMPOSITE_TEXT_WITH_EXTENT`, each constituent
literal becomes a separate text entity with its own placement and font.
The source identifies both the group (`target_id`) and the individual
literal (`entity_id`). DXF keeps these lines as separate TEXT entities.

By default, live SVG uses cap height for horizontal labels in compatible browsers.
Some KOSCAD 1.1 symbols store the attribute tag's width even for a short
value. The renderer estimates the advance from half-width and full-width
cells for the library's Dotum spacing convention. Other labels use
their declared extent, with a correction for oversized attribute tags.

### Dimensions and leaders

`drawing.callouts` groups the displayed strokes and labels by occurrence.
Each `Callout` retains its STEP id, related text groups, visibility flags,
extension and dimension lines, arrowheads, text roles and measured quantities.
Use `item.source.callout_id`, `callout_order` and `role` to find the
corresponding graphics. The labels are preserved verbatim. The declared
value, unit id and tolerances remain in the source units, while reference
points follow the placement. A scaled insertion or a text override can
make all three values different.

DXF uses the supplied graphics by default. With `native_annotations=True`,
identified dimensions become `DIMENSION` entities with the original graphics
in anonymous blocks. Supported leader paths become `LEADER` entities.
Their original terminators and text remain separate to preserve placement.
Declared measurements are also recorded in `EZKOSDIC` XDATA. Incomplete
annotations retain the available graphics. When the source geometry allows,
the exporter stores each dimension's text style, height, arrow size and
extension line offsets. A font mapping applies to both the original text
and the dimension's editable style. Only settings shared by all dimensions
become drawing defaults.
CAD applications may regenerate dimension graphics on editing. This option
does not reconstruct parametric constraints or live object associations.

### Clipping and layout behavior

Camera windows and closed shape masks intersect in sheet coordinates.
The reader trims lines, polylines, arcs, ellipses, Bézier spans and fills
with holes. Set `clip=False` to ignore camera masks. `clip_tolerance`
controls tessellation when a curved clipping boundary requires sampling.
It is measured in sheet units for `paper` and millimetres for `layout`.
The default is one millionth of the image diagonal, bounded between
`1e-9` and `0.01`. Check `clipped_count` and `outside_count` on the
drawing for the number of affected and discarded occurrences.

A native layout keeps shared model geometry and converts physical sheet
dimensions to millimetres. DXF `$INSUNITS` preserves the model unit,
including micrometres and kilometres. Window twist, zoom, masks and layer
freezing belong to individual viewports. Flattening a block or callout
may create separate layers for items that inherit different visibility
from their parents. Disjoint regions with separate bounding
boxes can share the model through multiple viewports. Nonuniform scales,
disabled clipping, ambiguous masks and excess viewports fall back to placed
paper geometry with a `paper-view` diagnostic.

The IR omits the plot size if the sheet dimensions or units are missing
or invalid. DXF keeps the writer's default page settings and reports
`default-dxf-paper`. When a KOSCAD view uses a zero direction and the
image box and view target share a placement, that placement is applied
once. A shared camera box with invalid extents retains recoverable
geometry without a rectangular cut.

For readers that merge paper and model space or ignore viewports, use
`doc.write_dxf("print.dxf", space="paper")`. This keeps the drawing in
model space, sets its limits in the original sheet units and records the
physical print size in millimetres. You can add `native_annotations=True`
to keep supported dimensions and leaders editable. LibreCAD 2.2.0.2
uses drawing defaults for extension-line offsets when printing native
dimensions. Keep the default graphics for the closest print match.

Use SVG or native viewports when a clip edge crosses a label. A flattened
sheet retains the complete label on partial intersection and reports
`partial-text-clip`. An open mask is diagnosed and the enabled rectangular
window still applies. The physical sheet edge itself limits the SVG canvas.

## Coordinates and export

`doc.to_drawing()` resolves nested symbol placements, layer assignments,
styles and visibility. Set `include_hidden=True` to inspect hidden items.
Select a sheet or view by instance ID using `sheet_id` and `view_id`.
Items retain their sheet, view, model, placement path and source IDs.

Model coordinates use the length unit of the source model. Angles are in
radians, positive sweeps are counterclockwise, and placement matrices
`(a, b, c, d, tx, ty)` map `(x, y)` to `(a*x + c*y + tx, b*x + d*y + ty)`.
A repeated final composite segment is suppressed only when the preceding
edges already form a closed loop. `drawing.normalized_closures` counts
these cases. The source references remain intact.

```python
from pathlib import Path

import ezkosdic

doc = ezkosdic.readfile("examples/plate.stp")
result = doc.to_ir()
print(result.statistics)
dxf = result.to_dxf()
Path("plate.dxf").write_bytes(dxf.data)
for warning in dxf.warnings:
    print(warning)
```

You can also call `doc.write_dxf("plate.dxf")` or `doc.to_dxf()` directly.
The optional `dxf` extra provides validation and primitive export through
`cad2d-ir`. The layout and native annotation writers use `ezdxf` inside
`ezkosdic`. Use `doc.to_ir(validate=False)` to build the IR dictionary
without the extra. IR 0.3 carries `"kosdic"` in `source.metadata.format`
and uses `"unknown"` in the schema-constrained `source.format` field.

The exporter preserves reusable blocks by default. Use `preserve_blocks=False`
to flatten them. An insertion requiring shear triggers flattening with a
diagnostic. Review `result.diagnostics` and `result.statistics` for
approximated and skipped items. Counts precede block reuse. In layout
mode a shared model is counted once and fallback paper geometry is
counted separately.

## CLI

```sh
ezkosdic inspect examples/plate.stp --full
ezkosdic entity examples/plate.stp 33
ezkosdic drawing examples/plate.stp --sheet 15 --view 10 -o drawing.json
ezkosdic ir examples/plate.stp --no-validate -o plate.json
ezkosdic dxf examples/plate.stp --flatten -o plate-flat.dxf
ezkosdic drawing examples/layout.stp --space paper --sheet 80 -o sheet.json
ezkosdic svg examples/layout.stp --font-map "Dotum=Noto Sans CJK KR" -o sheet.svg
ezkosdic svg examples/layout.stp --viewer-text -o viewer.svg
ezkosdic svg examples/plate.stp --shx-font KOSDICES.shx --shx-font KOSDICHS.shx -o strokes.svg
ezkosdic dxf examples/layout.stp --space layout --native-annotations -o sheet.dxf
ezkosdic dxf examples/layout.stp --space paper --clip-tolerance 0.001 -o flat.dxf
ezkosdic stp drawing.kos -o extracted.stp
ezkosdic preview drawing.kos -o thumb.png
```

JSON goes to stdout unless an output path is supplied. Conversion
diagnostics and counts go to stderr. Use `--force` to replace an existing
output. The CLI rejects the input file as the output path. Repeat
`--font-map SOURCE=TARGET` to set multiple substitutions for SVG, IR or DXF.

## Scope

| Area | Current behavior |
| --- | --- |
| Containers | Plain Part 21 with a KOSDIC schema, or one STP member in a single-folder MSZIP cabinet. Optional trailing metadata is compared with the STEP header. |
| Geometry | Lines, polylines, circles, arcs, ellipses, composite curves, Bézier controls and dot markers. |
| Text | Korean and Latin text, attribute values, alignment, width, slant, rotation, mirroring, font substitution and optional KOSDIC stroke lettering in SVG. |
| Fills | Closed solid boundaries, circular bulges, holes and supported line hatches. Elliptical and spline boundaries use sampled geometry with diagnostics. |
| Annotations | Linear, angular, radial and diameter dimensions, leader and balloon graphics, structured text, terminators and associated measurements when present. |
| Paper | View and sheet placements, title and border geometry, layer visibility, rectangular and shaped masks, physical plot size, sheet number and revision metadata. |
| Limitations | Live text metrics, vertical text, blanked and integral symbols and sampled curves can differ between renderers. DXF skips individual literals containing line breaks. External raster content is unavailable. Open fill loops and malformed geometry are reported. Unsupported records remain accessible through the document. |

Input limits include 128 MiB for both the file and expanded STEP data,
8 MiB for the header, 400,000 instances and four million preview pixels.
The reader never fetches external files. It has no KOSDIC writer.

## Development

```sh
cargo test --locked
uv sync --locked --extra dxf
uv run --locked --extra dxf pytest -q
uv run --locked --extra dxf ruff check src tests scripts
uv run --locked --extra dxf python scripts/check_corpus.py examples --dxf both --layouts
```

The default Rust crate exposes `inspect`, `parse` and
`Document::to_drawing` independently of Python. PyO3 bindings use the
`python` feature. For sheet geometry set `DrawingOptions.space` to
`drawing::Space::Paper`. After modifying Rust, rebuild the local extension with
`uv run --locked --extra dxf maturin develop --release --locked`.

For optional local corpus checks, replace `examples` with a directory of
KOSDIC files and add `--compare-stp` to compare every expanded record.
`--dxf both` validates both export modes against the IR JSON Schema,
writes temporary DXF files, reopens them with `ezdxf`, checks the emitted
records including text placement and font tables, and audits the drawings.
Add `--layouts` to validate flattened sheets, layout names, drawing units,
sizes, viewport matrices, masks and frozen layers. It also checks SVG
dimensions, text and clip references for each sheet of positive size.

To check stroke lettering independently of DXF, use the `shx` extra
and pass the fonts to the same script.

```sh
python scripts/check_corpus.py examples --shx-font KOSDICES.shx --shx-font KOSDICHS.shx
```

The report counts stroke labels, placed glyphs and nonblank labels that
fell back to live text. It also verifies each label and glyph reference.
Use `--jobs 4` to run large directories in parallel. The report can
include local filenames on failure. Keep reports containing private
information local.
