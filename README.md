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

For [saved preview matching](#matching-a-saved-thumbnail), install
`python -m pip install '.[preview]'`. Add `shx` as in `'.[preview,shx]'`
to supply your own stroke fonts.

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
text and viewport masks. Paper SVG needs a positive sheet size. The base
package includes the SVG renderer.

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

Polyline start and end widths are available in `source.segment_widths`
when the numbered curve styles match the edges. Each pair uses the
original coordinate system. Clipping interpolates widths at the new
endpoints. SVG draws tapered straight and bulged edges as contours.
For dashed lines the contour clips the strokes. On an affine image of a
circular arc, dash spacing follows the angle on an equal-area circle.
IR stores the projected linear and circular widths in
`metadata.kosdic.segment_widths`. Use `IRResult.to_dxf()` or
`doc.write_dxf()` to restore editable DXF polyline widths and bulges.
Flattening a nonuniform insertion can project oblique end faces or turn
arcs into ellipses. For these projections the DXF writer uses a scaled
block containing the original widths. Check `metadata.kosdic.width_insert`
and the export diagnostics. If the source was already elliptical, the IR
preserves the original pair in source metadata only.

Choose how the flattened sheet handles geometric widths with `stroke_mode`.

| Mode | Paper geometry | Default for |
| --- | --- | --- |
| `"centerline"` | Trim each centreline and interpolate the start and end widths. | `to_paper()`, `to_drawing(space="paper")` |
| `"mask"` | Keep editable widths and clip the visible stroke with a spatial filter. A wide edge can be visible even if its centreline is outside the camera. | Paper IR, paper DXF and flattened views on a layout |
| `"outline"` | Expand each wide edge, dash or dot to a solid fill before clipping. Straight edges and constant-width circular arcs can retain analytic boundaries. | Opt in with `space="paper"` |

For example, a renderer that drops widths inside a nonuniform block might
show an elliptical centreline. For printing, use the filled contours.

```python
doc.write_dxf("print.dxf", space="paper", stroke_mode="outline")
```

In mask mode, apply each polygon in `source.stroke_clip` to the stroke.
The IR keeps the polygons in `source.metadata.stroke_clip`. Like a label
clip, the filter belongs to the occurrence on the sheet. A CAD reader
must support XCLIP to use it. In outline mode, `clip_tolerance` also
controls the sampling of tapered arcs and elliptical contours.
Very dense or invalid dash patterns retain the editable curve with a
`dashed-stroke` diagnostic. The stroke mode only affects paper geometry.
SVG uses its own vector paths and clipping masks.

### Viewer and saved preview windows

Use `viewer_size` to fit a sheet into the **client area** of KOSDIC
Viewer 1.3.001. Supply the canvas dimensions in pixels, excluding the
toolbars and status bar. This mode uses a black background, pixel-centred
hairlines, inclusive rectangular masks and the viewer's label placement.

```python
doc = ezkosdic.readfile("examples/plate.stp")
doc.write_svg("client.svg", viewer_size=(1246, 785))
```

By default the text stays selectable. Install
`python -m pip install '.[viewer]'` to draw outlines from a local TTF or
OTF file, or a specific face in a collection. Use a zero-based face index.
The SVG contains paths for the glyphs it uses. Check your font's embedding
terms before sharing the output.

```python
doc.write_svg(
    "outline.svg",
    viewer_size=(1246, 785),
    viewer_font=("NotoSansCJK-Regular.ttc", 1),
)
```

The viewer mode also supports the SHX files described below. An explicit
`font_map` entry selects live text. Otherwise SHX takes priority, followed
by `viewer_font`, then live text. Viewer mode uses a shared proportional
face for live labels. Use `font_map` to override it for selected source
fonts. The outline renderer leaves complex runs and labels with missing
glyphs to the browser. Viewer-specific attribute
values, shared-model layer freezing and frame visibility apply only to
this rendering. Inspect `data-viewer-hidden` groups for suppressed items.
For example, the viewer shows the border and title block of
`examples/layout.stp` but hides its two views because their clipping
frames are missing from the sheet. Omit `viewer_size` to render both
views from their camera definitions, including the dimensions and leader.
These display rules are based on observed viewer behaviour. Other versions,
fonts and window sizes can give different results.

To reproduce a **saved KOSCAD preview**, choose `preview_window=True`
instead. This mode draws vectors in the unrotated `!DP` rectangle of one
translated, unscaled view. It uses the thumbnail dimensions when available
and never copies image pixels into the SVG. A valid preview can show a
zero-height symbol or a drawing with invalid paper extents. The sheet
dimensions in the document stay unchanged.

```python
symbol = ezkosdic.readfile("symbol.kos", preview=True)
symbol.write_svg("symbol.svg", preview_window=True)
```

For KOSDIC 1.1 files whose `!DA` converter is `KOSDIC변환기` or `KOSCAD`,
the renderer aligns the preview rectangle to pixel centres when the
aspect ratios agree within a few pixels. It preserves large margins.
Hairlines use one-pixel vector strips with both endpoints included.
When a stroke passes halfway between two pixels, the renderer estimates
which one the converter selected from the slope and direction. For solid
lines the converter grid treats a style weight below 1/8 pixel as a
hairline. A narrow geometric band keeps both edges, including on small
rounded corners. This device grid is specific to the saved resolution.
Use the ordinary paper SVG for continuous zoom and printing.

For `KOSDIC변환기` files whose drawing index identifies AutoCAD
`R15(2002)`, the preview estimates circular hairlines with equal steps
per quadrant, targeting a maximum deviation of 0.1 pixel on a full
turn before rounding. Elliptical hairlines use equal parameter steps
along the source axes. The renderer estimates at least 33 steps per
turn and allows odd counts. These rules are empirical. `preview_fit`
can refine the subdivision when the thumbnail shows clear edges.

At thumbnail resolution the renderer centres simple dashes on open arcs
and fits a whole number of repeats around a circle. On the converter grid
it places dashes, dots and chain marks by their distance along the original
curve before rounding each mark. Straight dotted lines keep both endpoints.
Dotted arcs use the remaining length for a short stroke at each end.
Dense repeats can appear continuous. Unsupported patterns and runs that
exceed the expansion limits keep the ordinary SVG stroke.

A small solid dot formed by two adjacent, diameter-wide semicircles
retains both arcs and a one-pixel minimum pen. Some symbols use solid
disks for sand grains. On the converter grid, tiny disks and hollow
circles use eight rim positions when each chord fits in one pixel.
Only disks fill the interior.

Sparse hatches expand to clipped strokes. On the converter grid, the
renderer intersects continuous rows with small line and circular arc
boundaries before rounding the endpoints. The SVG clip preserves holes.
A subpixel dot can span adjacent pixels when it crosses a pixel boundary.
Dense hatches use SVG patterns.

For KOSCAD 1.1 it can recover two retraced solid triangles sharing a
rectangle's diagonal. These paths carry `data-preview-repair`. With
`preview=False` the window still works in drawing units without pixel
adjustments. Missing, conflicting or unsupported windows raise `ValueError`.

### Matching a saved thumbnail

Use `preview_fit=True` when you want to match the appearance of a saved
KOSCAD thumbnail. It implies `preview_window=True`. This option uses NumPy
and Pillow to estimate display parameters from the embedded image. The
output still consists of vector paths and text.

```python
import ezkosdic

doc = ezkosdic.readfile("symbol.kos", preview=True)
doc.write_svg("matched.svg", preview_fit=True)
doc.write_svg(
    "matched-strokes.svg",
    preview_fit=True,
    shx_fonts=["KOSDICES.shx", "KOSDICHS.shx"],
)
```

Inspect the SVG's `data-preview-fit` attributes to see what changed.

| Value | Adjustment |
| --- | --- |
| `live` | Align selectable capitals, digits, Hangul syllables, hyphens and slashes. Separate ink from a differently coloured frame and check adjoining digit strokes for gaps. |
| `lettering` | Align supplied SHX strokes in a label's local frame. Separate parts of an upright Hangul glyph can have different heights when there is a clear gap. |
| `phase` | Align the repeat origin of a sand hatch and resolve dots crossing a pixel corner. Preserve the angle, spacing, stagger and dash pattern. |
| `rounding` | Resolve uncertainty at a line endpoint or a sequence of half-pixel ties when supported by the saved view. |
| `chords` | Display a circle or circular arc as inscribed chords when the saved view shows straight facets. |
| `subdivision` | Select finer chords for a circular or elliptical hairline supported by the saved edges. Each chord deviates by less than a pixel before rounding. |
| `rim` | Draw a one-pixel outline on a solid polygon when all of its rings match the saved view. Only align the interior to snapped vertices if the outside of the contour is clear. |
| `boundary` | Include an outer row or column when the sole full-sheet window leaves a one-pixel margin and the saved image shows a stroke along that edge. Partial windows and explicit clipping shapes keep their masks. |

Some saved circular arcs use very short steps even for a partial turn.
For arcs up to 600 pixels long the renderer also tests a 600-step
subdivision. It requires at least 98% of the proposed pen positions to
match visible edges and removes consecutive duplicate vertices.

The renderer keeps the source text, including characters missing from
the thumbnail. It falls back to the ordinary preview for unsupported or
ambiguous features and when no bitmap is available. Estimates are bounded
per sheet. A stale or low-resolution image can still be misleading.
Use `preview_window=True` alone for a comparison independent of the image
content. Neither preview option changes the parsed geometry, paper
drawing, IR or DXF. Choose only one of `--preview-window`, `--preview-fit`
and `--viewer-size` on the command line.

### Fonts and text placement

SVG keeps text selectable by default. Korean fallbacks include Dotum,
Noto Sans CJK KR and Malgun Gothic. Serif and fixed-width faces have
separate fallback lists. DXF stores the collection file and
the face together, for example `gulim.ttc` and
[Dotum](https://learn.microsoft.com/en-us/typography/font-list/dotum).
The source font stays available as `Text.font`.

At preview resolution the renderer also positions spaced Hangul headings
and compressed sign labels. Depending on the lettering, it can request
Lato, Ubuntu, Noto Sans or Noto Sans CJK KR Light. Live text appearance
depends on the available local fonts and the SVG renderer.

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
name. Missing glyphs or vertical metrics trigger fallback for the whole
label. No fonts ship with the reader. The renderer only opens font files
passed explicitly through `shx_fonts` or `viewer_font`.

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
In a saved preview window, the SHX renderer estimates pen thickness at
the thumbnail resolution. For KOSCAD 1.1 labels with a gap of 0.3332
times the box width, the original spelling `Dotum.ttf` is a heuristic for
proportional advances. The common `dotum.ttf` spelling uses the cell grid.
This distinction applies only to preview layout. Font substitution always
ignores case. Some short drafting labels, including lane markings, use
an estimated pitch based on cap height in this mode. This includes
numeric attributes in `GENERAL` balloons. For compressed `STXT` and
`WSTXT` table rows, the width factor positions the attribute value while
the digits keep their full pitch. Some sign measurements and `SYMBTEXT`
identifiers use a similar correction. Mixed identifiers reserve two
half-width cells per Hangul syllable. In `SIGNTXT` place names, an
AutoCAD R15 source recorded in the drawing index also indicates full
syllable advances. Compressed `TXT-T` room labels and short `HS` codes
can have different widths for centring and display. For `WGTXT` and
`WMTXT` fields the renderer distinguishes short keys from wider drafting
values using the source tag and its extent. In a level annotation
such as `WL (±) 0.00`, the sign takes one Latin cell. For R15 Hangul
survey attributes the preview shifts the start or end anchor along
the local baseline, including rotated labels.
The original authoring font and the saved preview can differ from the
font reference in the file.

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

For a blanked arrow, box or dot, check `source.blanked`. SVG paints the
background inside the marker. DXF puts a `WIPEOUT` immediately behind the
outline. Round masks are polygonal, with a separate circular or elliptical
stroke. A flattened clip that cuts a marker creates a `terminator_mask`
fill for its visible interior, keeping clip edges out of the stroke.
Clipping divides interiors with holes into adjacent strips where possible.
The DXF writer converts each simple region into its own mask. Unresolved
holes keep a white solid hatch. Readers that ignore wipeouts may
show lines through the marker. The observed 1.1 viewer convention keeps
these symbols as outlines.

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

When a camera cuts through a label, the flattened drawing reports
`partial-text-clip` and stores the aperture in `source.text_clip`. In the
IR, see `source.metadata.text_clip`. A flattened DXF or layout fallback
keeps one editable `TEXT` in a block. Each visible region uses a reference
to that block with its own
[XCLIP boundary](https://help.autodesk.com/cloudhelp/2023/ENU/AutoCAD-Core/files/GUID-58C43BAA-B13F-479F-BA00-932BB75AD2C6.htm).
A reader that ignores spatial filters can show the whole label. If no
simple clipping polygons are available, the diagnostic records this
and DXF keeps the full label. Use SVG or a native viewport in that case.

An open mask is diagnosed and the enabled rectangular window still
applies. The physical sheet edge itself limits the SVG canvas.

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
ezkosdic svg examples/plate.stp --viewer-size 1246x785 -o client.svg
ezkosdic svg examples/plate.stp --viewer-size 1246x785 --viewer-font NotoSansCJK-Regular.ttc --font-index 1 -o outline.svg
ezkosdic svg examples/plate.stp --shx-font KOSDICES.shx --shx-font KOSDICHS.shx -o strokes.svg
ezkosdic svg symbol.kos --preview-window -o symbol.svg
ezkosdic svg symbol.kos --preview-fit --shx-font KOSDICES.shx --shx-font KOSDICHS.shx -o matched.svg
ezkosdic dxf examples/layout.stp --space layout --native-annotations -o sheet.dxf
ezkosdic dxf examples/layout.stp --space paper --clip-tolerance 0.001 -o flat.dxf
ezkosdic dxf examples/layout.stp --space paper --stroke-mode outline -o print.dxf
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
| Geometry | Lines, variable-width polylines, circles, arcs, ellipses, composite curves, Bézier controls and dot markers. |
| Text | Korean and Latin text, attribute values, alignment, width, slant, rotation, mirroring, font substitution and optional KOSDIC stroke lettering in SVG. |
| Fills | Closed solid boundaries, circular bulges, holes and supported line hatches. Elliptical and spline boundaries use sampled geometry with diagnostics. |
| Annotations | Linear, angular, radial and diameter dimensions, leader and balloon graphics, structured text, terminators and associated measurements when present. |
| Paper | View and sheet placements, title and border geometry, layer visibility, rectangular and shaped masks, physical plot size, sheet number and revision metadata. |
| Limitations | Live text metrics, vertical text, blanked and integral symbols and sampled curves can differ between renderers. DXF skips individual literals containing line breaks. External raster content is unavailable. Open fill loops and malformed geometry are reported. Unsupported records remain accessible through the document. |

Check `drawing.diagnostics` when working with legacy symbols.
`inferred-closing-edge` indicates a KOSCAD 1.1 composite with a repeated
first reference, a zero-length final edge and consistent width pairs.
`trimmed-hatch` reports boundaries joined at intersections on the supplied
curves. `joined-spline-fill` reports small gaps closed between fitted
splines. Original Part 21 records remain available through `raw_entity()`.

Input limits include 128 MiB for both the file and expanded STEP data,
8 MiB for the header, one million instances, 16 million tokens and four
million preview pixels. One drawing request can place up to one million
primitives. Input beyond a limit raises `ParseError` with a message that
starts with `limit exceeded`.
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

## License

ezkosdic is distributed under the [MIT License](LICENSE).
