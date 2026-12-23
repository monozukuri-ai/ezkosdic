"""Independent CAD and DIB fixtures for the optional preview renderer."""

import math
import re
from dataclasses import replace
from io import BytesIO
from xml.etree import ElementTree as ET

import pytest
from kosdic_data import FILL, lettering, scene

import ezkosdic as kos
from ezkosdic.__main__ import main

pytest.importorskip("numpy")
Image = pytest.importorskip("PIL.Image")
ImageDraw = pytest.importorskip("PIL.ImageDraw")

CIRCLE = """
#100=CIRCLE('',#110,26.);
#101=STYLED_ITEM('Edges',(#35),#100);
#109=CARTESIAN_POINT('',(60.,40.));
#110=AXIS2_PLACEMENT_2D('',#109,#2);
"""


def blank(scale=1):
    return Image.new("RGB", (240 * scale, 160 * scale), "white")


def saved_preview(image, body=CIRCLE, *, items="#101", hairline=True):
    bmp = BytesIO()
    image.save(bmp, "BMP")
    dib = bmp.getvalue()[14:]
    header = f"""!Drawing_Preview_Information();
!DP('도면가로크기','120','1','');
!DP('도면세로크기','80','2','');
!DP('도면미리보기','{dib.hex()}','3','');
!DP('사용자정의요소','0,0','4','도면뷰잉최소점');
!DP('사용자정의요소','120,80','5','도면뷰잉최대점');
!DP('사용자정의요소','0,0','6','View기준점');
!DP('사용자정의요소','0','7','View회전값');
"""
    data = scene(body, items, metadata=header, encoding="utf-8")
    if hairline:
        data = data.replace(b"MEASURE(0.25)", b"MEASURE(0.)")
    return data.replace(b"KOSDIC : 1.2", b"KOSDIC : 1.1")


def polygon(n=8, *, start=0, sweep=math.tau, filled=False, scale=1):
    image = blank(scale)
    pts = [
        (scale * (120 + 52 * math.cos(a)), scale * (80 - 52 * math.sin(a)))
        for a in (start + sweep * i / n for i in range(n + 1))
    ]
    draw = ImageDraw.Draw(image)
    if filled:
        draw.polygon(pts, fill="red")
    else:
        draw.line(pts, fill="black")
    return image


@pytest.mark.parametrize("n", [8, 12, 16])
def test_explicit_fit_preserves_the_circle_and_selects_the_supported_polygon(n):
    doc = kos.loads(saved_preview(polygon(n, scale=2)))
    original = doc.to_svg(preview_window=True)
    paper = doc.to_svg()
    drawing = doc.to_paper(clip=False)
    assert "A26 26" in original
    svg = doc.to_svg(preview_fit=True)
    root = ET.fromstring(svg)
    assert root.find(".//{*}image") is None
    path = root.find(".//{*}path[@data-preview-fit='chords']")
    assert path is not None
    d = path.get("d")
    assert d.startswith("M86 40L") and d.count("L") == n - 1 and d.endswith("Z")
    assert "A" not in d
    assert doc.to_svg(preview_window=True, preview_fit=True) == svg
    assert doc.to_svg(preview_window=True) == original
    assert doc.to_svg() == paper and "A26 26" in paper
    assert doc.to_paper(clip=False) == drawing
    assert next(drawing.of_kind("circle")).geometry == kos.Circle((60, 40), 26)
    assert "A26 26" in doc.to_svg(viewer_size=(240, 160))


def test_blank_unrelated_and_smooth_thumbnails_keep_analytic_curves():
    smooth, solid, unrelated, dense = blank(), blank(), blank(), blank()
    ImageDraw.Draw(smooth).ellipse((68, 28, 171, 131), outline="black")
    ImageDraw.Draw(solid).ellipse((68, 28, 171, 131), fill="black")
    ImageDraw.Draw(unrelated).line((0, 80, 239, 80), fill="black")
    ImageDraw.Draw(dense).rectangle((8, 8, 230, 150), fill="red")
    for image in (blank(), smooth, solid, unrelated, dense, polygon(16), polygon(24)):
        doc = kos.loads(saved_preview(image))
        assert doc.to_svg(preview_fit=True) == doc.to_svg(preview_window=True)
    doc = kos.loads(saved_preview(polygon()), preview=False)
    assert doc.to_svg(preview_fit=True) == doc.to_svg(preview_window=True)


def test_preview_fit_is_optional_and_exclusive_with_the_viewer(tmp_path):
    data = saved_preview(polygon())
    src, out = tmp_path / "example.stp", tmp_path / "example.svg"
    src.write_bytes(data)
    with pytest.raises(ValueError, match="viewer_size"):
        kos.loads(data).to_svg(preview_fit=True, viewer_size=(240, 160))
    kos.loads(data).write_svg(out, preview_fit=True)
    svg = out.read_text(encoding="utf-8")
    assert 'data-preview-fit="chords"' in svg
    out = tmp_path / "cli.svg"
    assert main(["svg", str(src), "--preview-fit", "-o", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == svg


def arc(sweep):
    sense = ".T." if sweep > 0 else ".F."
    return (
        CIRCLE.replace("(#35),#100", "(#35),#102")
        + f"""
#102=TRIMMED_CURVE('',#100,(PARAMETER_VALUE(0.)),(PARAMETER_VALUE({sweep})),{sense},.PARAMETER.);
"""
    )


@pytest.mark.parametrize("sweep", [math.tau / 3, -math.tau / 3])
def test_signed_arcs_keep_their_endpoints_and_exclude_weighted_strokes(sweep):
    image = polygon(3, sweep=sweep)
    doc = kos.loads(saved_preview(image, arc(sweep)))
    root = ET.fromstring(doc.to_svg(preview_fit=True))
    path = root.find(".//{*}path[@data-preview-fit='chords']")
    points = [tuple(map(float, p.split())) for p in path.get("d")[1:].split("L")]
    assert len(points) == 4
    assert points[0] == (86.0, 40.0)
    assert points[-1] == pytest.approx((47, 40 + 26 * math.sin(sweep)))
    assert next(doc.to_paper().of_kind("arc")).geometry.sweep == pytest.approx(sweep)
    heavy = kos.loads(saved_preview(image, arc(sweep), hairline=False))
    assert heavy.to_svg(preview_fit=True) == heavy.to_svg(preview_window=True)


def test_solid_circle_and_its_outline_share_the_display_convention():
    body = (
        CIRCLE
        + """
#140=ANNOTATION_FILL_AREA('',(#100));
#141=(ANNOTATION_FILL_AREA_OCCURRENCE($)REPRESENTATION_ITEM('Edges')STYLED_ITEM((#142),#140));
#142=PRESENTATION_STYLE_ASSIGNMENT((#143));
#143=FILL_AREA_STYLE('',(#144));
#144=FILL_AREA_STYLE_COLOUR('',#30);
"""
    )
    data = saved_preview(polygon(12, filled=True), body, items="#141,#101")
    root = ET.fromstring(kos.loads(data).to_svg(preview_fit=True))
    paths = root.findall(".//{*}path[@data-preview-fit='chords']")
    assert len(paths) == 2
    assert paths[0].get("d") == paths[1].get("d")


SAND = """
#100=ANNOTATION_FILL_AREA('',(#111));
#101=(ANNOTATION_FILL_AREA_OCCURRENCE($)REPRESENTATION_ITEM('Edges')STYLED_ITEM((#102),#100));
#102=PRESENTATION_STYLE_ASSIGNMENT((#103));
#103=FILL_AREA_STYLE('Points',(#104,#108));
#104=FILL_AREA_STYLE_HATCHING('',#32,#105,#1,#1,0.);
#105=ONE_DIRECTION_REPEAT_FACTOR('',#106);
#106=VECTOR('',#107,9.);
#107=DIRECTION('',(0.,1.));
#108=FILL_AREA_STYLE_HATCHING('',#32,#109,#1,#1,1.5707963267948966);
#109=ONE_DIRECTION_REPEAT_FACTOR('',#110);
#110=VECTOR('',#115,13.);
#111=POLYLINE('',(#1,#112,#113,#114,#1));
#112=CARTESIAN_POINT('',(120.,0.));
#113=CARTESIAN_POINT('',(120.,80.));
#114=CARTESIAN_POINT('',(0.,80.));
#115=DIRECTION('',(-1.,0.));
"""


def dot_document(image, dash=0.01, gap=9.99):
    data = saved_preview(image, SAND).replace(
        b"#31=PRE_DEFINED_CURVE_FONT('continuous');",
        f"#31=CURVE_STYLE_FONT('dots',(#150));#150=CURVE_STYLE_FONT_PATTERN({dash},{gap});".encode(),
    )
    return kos.loads(data)


def sand_pixels():
    return {(x, y) for x in range(6, 240, 20) for y in range(7, 160, 18)} | {
        (x, y) for x in range(12, 240, 26) for y in range(13, 160, 20)
    }


def adjusted_dots(svg):
    root = ET.fromstring(svg)
    paths = root.findall(".//{*}path[@data-preview-fit='phase']")
    assert len(paths) == 2
    actual = set()
    for path in paths:
        assert path.get("clip-path") == "url(#hatch0)"
        assert path.get("shape-rendering") == "crispEdges"
        for x, y in re.findall(r"M(-?[\d.]+) (-?[\d.]+)h0\.5", path.get("d")):
            col, row = round(2 * float(x)), int(160 - 2 * float(y))
            if 0 <= col < 240 and 0 <= row < 160:
                actual.add((col, row))
    return actual


def test_shifted_sand_repeats_reconstruct_missing_dots_and_keep_cad_clips():
    image = blank()
    # Leave one dot out and introduce a speck not on either lattice.
    pixels = sand_pixels()
    for xy in pixels - {(26, 25)} | {(31, 39)}:
        image.putpixel(xy, (0, 0, 0))
    doc = dot_document(image)
    model = doc.to_drawing()
    svg = doc.to_svg(preview_fit=True)
    root = ET.fromstring(svg)
    assert root.find(".//{*}image") is None
    assert adjusted_dots(svg) == pixels
    assert model == doc.to_drawing()
    assert all(line.base == (0, 0) for line in model.entities[0].geometry.pattern_lines)
    assert "data-preview-fit" not in doc.to_svg(preview_window=True)


def test_subpixel_hatch_endpoints_share_one_phase_across_all_rows():
    # The repeating dash is 0.1 pixel long and the period is 20.25 pixels.
    # In every fourth column both ends occupy different pixels.
    pixels = {
        (math.floor(6.95 + i * 20.25 + dx), y)
        for i in range(12)
        for y in range(7, 160, 18)
        for dx in (0, 0.1)
    } | {
        (x, math.floor(153.05 - j * 20.25 - dy))
        for x in range(12, 240, 26)
        for j in range(8)
        for dy in (0, 0.1)
    }
    image = blank()
    for xy in pixels - {(7, 7), (12, 153)}:
        image.putpixel(xy, (0, 0, 0))
    doc = dot_document(image, 0.05, 10.075)
    assert adjusted_dots(doc.to_svg(preview_fit=True)) == pixels


def test_arbitrary_marks_and_dense_patterns_do_not_move_the_hatch():
    image = blank()
    ImageDraw.Draw(image).line([(15, 32), (190, 146), (50, 142)], "black")
    random_marks = dot_document(image)
    mixed = blank()
    for xy in sand_pixels():
        mixed.putpixel(xy, (0, 0, 0))
    for doc in (
        random_marks,
        dot_document(mixed, 0.5, 9.5),
        dot_document(mixed, 0.01, 0.4),
    ):
        assert doc.to_svg(preview_fit=True) == doc.to_svg(preview_window=True)


@pytest.mark.parametrize("rotated", [False, True])
def test_anchored_shx_label_uses_the_supplied_chevron_in_local_axes(tmp_path, rotated):
    pytest.importorskip("ezdxf")
    from test_shx import latin

    font = latin(tmp_path / "letter.shx")
    image = blank()
    points = [(111, 99), (125, 60), (139, 99)]
    if rotated:
        points = [(120 + y - 80, 80 - (x - 120)) for x, y in points]
    ImageDraw.Draw(image).line(points, fill="red", width=3)
    body = lettering(
        "A",
        font="dotum.ttf",
        height=20.0,
        width=20.0,
        spacing=6.664,
        direction="0.,1." if rotated else "1.,0.",
        extent=16.0,
    ).replace("15.,14.", "60.,40.")
    doc = kos.loads(saved_preview(image, body))
    source = next(doc.to_paper().of_kind("text")).geometry
    normal = doc.to_svg(preview_window=True, shx_fonts=font)
    assert "data-preview-fit" not in normal
    fitted = ET.fromstring(doc.to_svg(preview_fit=True, shx_fonts=font))
    label = fitted.find(".//{*}g[@data-preview-fit='lettering']")
    assert label is not None
    assert label.get("aria-label") == label.findtext("{*}title") == source.text == "A"
    start = float(label.find("{*}use").get("transform").split("(")[1].split()[0])
    assert -0.30 < start < -0.15
    assert next(doc.to_paper().of_kind("text")).geometry == source
    assert "data-preview-fit" not in doc.to_svg(
        preview_fit=True, shx_fonts=font, font_map={"*": "Local"}
    )
    stale = kos.loads(saved_preview(polygon(), body))
    assert stale.to_svg(preview_fit=True, shx_fonts=font) == normal


@pytest.mark.parametrize("thickness,expected", [(5, 5.1), (7, 6.1)])
def test_single_heavy_letter_keeps_its_pen_within_half_a_pixel(
    tmp_path, thickness, expected
):
    pytest.importorskip("ezdxf")
    from test_shx import latin

    # A crossbar and a long stem. The nominal pen is 8% of a 70 px cap.
    mark = bytes(
        [0, 2, 8, 0, 100, 1, 8, 100, 0, 2, 8, 206, 0, 1, 8, 0, 156, 2, 8, 70, 0, 0]
    )
    font = latin(tmp_path / "cross.shx", mark)
    image = blank()
    draw = ImageDraw.Draw(image)
    draw.line([(99, 46), (153, 46)], "black", width=thickness)
    draw.line([(126, 46), (126, 112)], "black", width=thickness)
    body = lettering(
        "A", font="dotum.ttf", height=35.0, width=35.0, spacing=11.662, extent=56.0
    ).replace("15.,14.", "60.,40.")
    doc = kos.loads(saved_preview(image, body))
    root = ET.fromstring(doc.to_svg(preview_fit=True, shx_fonts=font))
    use = root.find(".//{*}g[@data-preview-fit='lettering']/{*}use")
    sx, sy = map(float, use.get("transform").split("scale(")[1][:-1].split())
    actual = float(use.get("stroke-width")) * math.sqrt(sx * sy) * 70
    assert actual == pytest.approx(expected)


def centered_label(text):
    return lettering(
        text,
        font="dotum.ttf",
        height=20.0,
        width=20.0,
        spacing=6.664,
        extent=16.0 * len(text),
    ).replace("15.,14.", "60.,40.")


def test_isolated_live_capitals_retain_the_text_and_measured_cells():
    image = blank()
    draw = ImageDraw.Draw(image)
    # A nearby horizontal frame crosses both sides of the search area.
    draw.line((0, 57, 239, 57), "black")
    for x in (99, 129):
        draw.line((x, 61, x, 99), "black", width=2)
        draw.line((x + 16, 61, x + 16, 99), "black", width=2)
        draw.line((x, 83, x + 16, 83), "black", width=2)

    doc = kos.loads(saved_preview(image, centered_label("HH")))
    original = doc.to_svg(preview_window=True)
    root = ET.fromstring(doc.to_svg(preview_fit=True))
    text = root.find(".//{*}text[@data-preview-fit='live']")
    assert "".join(text.itertext()) == "HH"
    assert text.get("y") == "50"
    assert text.get("lengthAdjust") == "spacingAndGlyphs"
    spans = text.findall("{*}tspan")
    # Measure the centres and ink widths in device pixels. The side
    # bearings belong to the advance, outside the two uprights.
    assert len(spans) == 2
    centers = [120 + 0.4 * float(s.get("x")) for s in spans]
    advances = [float(s.get("textLength")) for s in spans]
    assert centers == pytest.approx([108, 138], abs=0.5)
    assert [0.4 * step * 0.71 for step in advances] == pytest.approx([18, 18])
    assert float(text.get("textLength")) == pytest.approx(sum(advances))
    assert "data-preview-fit" not in original
    assert doc.to_svg(preview_window=True) == original
    override = {"font_map": {"*": "Local face"}}
    assert doc.to_svg(preview_fit=True, **override) == doc.to_svg(
        preview_window=True, **override
    )


@pytest.mark.parametrize(("left", "moved"), [(107, True), (109, False)])
def test_large_live_cap_uses_both_edges_to_judge_a_small_shift(left, moved):
    image = blank()
    pen = ImageDraw.Draw(image)
    for x in (left + 1, left + 19):
        pen.line((x, 60, x, 99), "black", width=3)
    pen.line((left + 1, 80, left + 19, 80), "black", width=3)
    doc = kos.loads(saved_preview(image, centered_label("H")))
    xml = ET.fromstring(doc.to_svg(preview_fit=True))
    label = xml.find(".//{*}text")
    assert label.text == "H"
    assert (label.get("data-preview-fit") == "live") is moved
    if moved:
        assert 120 + 0.4 * float(label.get("x")) == pytest.approx(left + 10.5, abs=0.5)


@pytest.mark.parametrize("rise", [40, -40, 24])
def test_live_slash_needs_a_tall_rising_stroke_and_restores_the_baseline(rise):
    image = blank()
    pen = ImageDraw.Draw(image)
    for left in (80, 136):
        for x in (left, left + 21):
            pen.line((x, 60, x, 99), "black", width=3)
        pen.line((left, 80, left + 21, 80), "black", width=3)
    pen.line((111, 80 + rise // 2, 128, 80 - rise // 2), "black", width=3)
    doc = kos.loads(saved_preview(image, centered_label("H/H")))
    svg = ET.fromstring(doc.to_svg(preview_fit=True))
    label = svg.find(".//{*}text")
    assert "".join(label.itertext()) == "H/H"
    first, slash, last = label.findall("{*}tspan")
    assert first.get("y") is None
    if rise == 40:
        assert 80 + 0.4 * (float(slash.get("y")) - 42) == pytest.approx(80.5)
        assert last.get("y") == label.get("y")
    else:
        assert slash.get("y") is None


@pytest.mark.parametrize("row", [63, 77, 83])
def test_horizontal_bar_uses_its_own_height_and_restores_the_baseline(row):
    image = blank()
    pen = ImageDraw.Draw(image)
    for left in (80, 136):
        for x in (left, left + 21):
            pen.line((x, 60, x, 99), "black", width=3)
        pen.line((left, 80, left + 21, 80), "black", width=3)
    pen.line((109, row, 130, row), "black", width=3)
    doc = kos.loads(saved_preview(image, centered_label("H-H")))
    xml = ET.fromstring(doc.to_svg(preview_fit=True))
    (label,) = xml.findall(".//{*}text")
    assert "".join(label.itertext()) == "H-H"
    first, bar, last = label.findall("{*}tspan")
    assert first.get("y") is None
    if row == 63:
        # A mark near the cap line cannot be a mid-height hyphen.
        assert bar.get("font-size") is None
        assert bar.get("y") is None
        return
    assert last.get("y") == label.get("y")
    size = float(bar.get("font-size"))
    assert 100 < size <= 225
    center = float(bar.get("y")) - 0.375 * size
    assert 80 + 0.4 * center == pytest.approx(row + 0.5)


@pytest.mark.parametrize("kind", ["line", "solid", "overlap", "extra"])
def test_ambiguous_or_unrelated_ink_does_not_replace_live_cells(kind):
    image = blank()
    draw = ImageDraw.Draw(image)
    if kind == "line":
        draw.line((125, 61, 125, 99), "red")
    elif kind == "solid":
        draw.rectangle((111, 61, 139, 99), "red")
    else:
        draw.line([(111, 99), (125, 60), (139, 99)], "red", width=2)
        if kind == "overlap":
            draw.line((0, 80, 239, 80), "black")
        else:
            draw.line((144, 66, 144, 89), "black")
    doc = kos.loads(saved_preview(image, centered_label("A")))
    assert doc.to_svg(preview_fit=True) == doc.to_svg(preview_window=True)


def test_solid_patch_does_not_attract_shx_strokes(tmp_path):
    pytest.importorskip("ezdxf")
    from test_shx import latin

    font = latin(tmp_path / "letter.shx")
    image = blank()
    ImageDraw.Draw(image).rectangle((118, 60, 141, 102), "black")
    doc = kos.loads(saved_preview(image, centered_label("A")))
    assert doc.to_svg(preview_fit=True, shx_fonts=font) == doc.to_svg(
        preview_window=True, shx_fonts=font
    )


def sparse_tail(image, second_gap=69.99):
    additions = f"""
#160=FILL_AREA_STYLE_HATCHING('',#170,#162,#1,#1,0.);
#161=FILL_AREA_STYLE_HATCHING('',#171,#162,#1,#1,0.);
#162=ONE_DIRECTION_REPEAT_FACTOR('',#163);
#163=VECTOR('',#107,81.);
#170=CURVE_STYLE('',#172,POSITIVE_LENGTH_MEASURE(0.),#30);
#171=CURVE_STYLE('',#173,POSITIVE_LENGTH_MEASURE(0.),#30);
#172=CURVE_STYLE_FONT('long',(#174));
#173=CURVE_STYLE_FONT('longer',(#175));
#174=CURVE_STYLE_FONT_PATTERN(0.01,64.99);
#175=CURVE_STYLE_FONT_PATTERN(0.01,{second_gap});
"""
    body = SAND.replace("(#104,#108)", "(#104,#108,#160,#161)") + additions
    raw = saved_preview(image, body).replace(
        b"#31=PRE_DEFINED_CURVE_FONT('continuous');",
        b"#31=CURVE_STYLE_FONT('dots',(#150));#150=CURVE_STYLE_FONT_PATTERN(0.01,9.99);",
    )
    return kos.loads(raw)


def test_sparse_tail_requires_an_unambiguous_partition_of_the_pairs():
    def phases(doc):
        root = ET.fromstring(doc.to_svg(preview_fit=True))
        return root.findall(".//{*}path[@data-preview-fit='phase']")

    image = blank()
    for xy in sand_pixels() | {(17, 44), (147, 44), (54, 99), (194, 99)}:
        image.putpixel(xy, (0, 0, 0))
    paths = phases(sparse_tail(image))
    assert len(paths) == 4
    assert paths[-1].get("d").count("M") == 2
    assert paths[-2].get("d").count("M") == 2
    # Identical periods could claim the same pair. Keep both source origins.
    assert len(phases(sparse_tail(image, second_gap=64.99))) == 2
    image.putpixel((194, 99), (255, 255, 255))
    # A singleton cannot resolve one more family.
    assert len(phases(sparse_tail(image))) == 2


def test_dot_centres_are_clipped_before_snapping_to_a_boundary_pixel():
    from ezkosdic._svg_viewer import ViewerWindow, dot_clip

    d = dot_document(blank())
    fill = d.to_drawing().entities[0].geometry

    # The boundary x=19.9 cuts through the pixel at x=19.5. A second
    # point at x=20.1 lies outside, even though its stroke can overlap.
    def ring(left, right):
        point_list = (
            (left, 0.0),
            (right, 0.0),
            (right, 20.0),
            (left, 20.0),
            (left, 0.0),
        )
        return (replace(fill.loops[0][0], geometry=kos.Polyline(point_list, True)),)

    area = replace(fill, loops=(ring(0.0, 19.9), ring(8.0, 13.0)))
    grid = ViewerWindow(0.0, 20.0, 1.0, 22, 20, thumbnail=True)
    contains = dot_clip(area, grid.zoom)
    assert contains((19.8, 10.0)) and not contains((19.95, 10.0))
    assert not contains((10.0, 10.0))
    line = replace(fill.pattern_lines[0], base=(9.95, 10.0), offset=(0.0, 40.0))
    assert grid.hatch(line, (0.0, 0.0, 19.9, 20.0), contains) == ""
    line = replace(line, base=(9.8, 10.0))
    assert grid.hatch(line, (0.0, 0.0, 19.9, 20.0), contains) == "M19 9.5h1"


def test_mixed_live_text_keeps_spaces_and_the_original_syllable():
    image = blank()
    pen = ImageDraw.Draw(image)
    # Disconnected components per Hangul cell, then a space and a capital.
    pen.line([(68, 60), (90, 60), (90, 94)], "red", width=2)
    pen.line([(99, 56), (99, 103)], "red", width=2)
    pen.line([(99, 78), (109, 78)], "red", width=2)
    for x in (140, 159):
        pen.line([(x, 60), (x, 99)], "red", width=2)
    pen.line([(140, 79), (159, 79)], "red", width=2)
    doc = kos.loads(saved_preview(image, centered_label("가 H")))
    root = ET.fromstring(doc.to_svg(preview_fit=True))
    label = root.find(".//{*}text[@data-preview-fit='live']")
    assert "".join(label.itertext()) == "가 H"
    assert [el.text for el in label] == ["가", " ", "H"]
    assert next(doc.to_paper().of_kind("text")).geometry.text == "가 H"


def clipped_sector_document(guide_counts):
    """Two independent quarter-circles and one clipped arc on the same layer."""
    parts = []
    items = []
    image = blank()
    pen = ImageDraw.Draw(image)
    arcs = [
        (60, 60, 21.4, 3 * math.pi / 8, math.pi / 4, 1),
        (30, 37, 25, math.pi, math.pi / 2, guide_counts[0]),
        (90, 37, 29, 0, -math.pi / 2, guide_counts[1]),
    ]
    for j, (x, y, r, start, sweep, n) in enumerate(arcs):
        if not n:
            continue
        k = 150 + 10 * j
        sense = ".T." if sweep > 0 else ".F."
        parts.append(f"""
#{k}=CARTESIAN_POINT('',({x}.,{y}.));
#{k + 1}=AXIS2_PLACEMENT_2D('',#{k},#2);
#{k + 2}=CIRCLE('',#{k + 1},{float(r)});
#{k + 3}=TRIMMED_CURVE('',#{k + 2},(PARAMETER_VALUE({start})),(PARAMETER_VALUE({start + sweep})),{sense},.PARAMETER.);
#{k + 4}=STYLED_ITEM('Edges',(#35),#{k + 3});
""")
        items.append(f"#{k + 4}")
        vertices = [
            (2 * (x + r * math.cos(a)), 2 * (80 - y - r * math.sin(a)))
            for a in (start + sweep * i / n for i in range(n + 1))
        ]
        pen.line(vertices, "black")
    return kos.loads(saved_preview(image, "".join(parts), items=",".join(items)))


@pytest.mark.parametrize(
    "guides,expected",
    [((0, 0), False), ((2, 0), False), ((2, 3), False), ((2, 2), True)],
)
def test_clipped_arc_needs_consistent_evidence_in_its_own_group(guides, expected):
    doc = clipped_sector_document(guides)
    root = ET.fromstring(doc.to_svg(preview_fit=True))
    paths = root.findall(".//{*}path[@data-entity]")
    assert (paths[0].get("data-preview-fit") == "chords") == expected
    assert ("A" not in paths[0].get("d")) == expected
    for path, count in zip(paths[1:], (n for n in guides if n), strict=True):
        assert path.get("d").count("L") == count


def converter_preview(image, body, **options):
    raw = saved_preview(image, body, **options)
    index = """!Drawing_Additional_Information();
!DA('변환소프트웨어명','KOSDIC변환기','1','');
""".encode()
    return raw.replace(b"ENDSEC;", index + b"ENDSEC;", 1)


def test_koscad_converts_both_ends_to_pixel_centres_only_for_matching_aspects():
    def render(image):
        doc = kos.loads(converter_preview(image, arc(math.pi / 2)))

        def edge(**options):
            return ET.fromstring(doc.to_svg(**options)).find(".//{*}path[@data-entity]")

        assert edge().get("transform") is None
        return edge(preview_window=True)

    curve = render(blank())
    assert curve.get("shape-rendering") == "crispEdges"
    assert curve.get("d").endswith("A26 26 0 0 1 60 66")
    scale = list(map(float, curve.get("transform")[7:-1].split()))
    assert scale == pytest.approx([239 / 240, 0, 0, 159 / 160, 0.25, 0.25])
    padded = render(Image.new("RGB", (280, 160), "white"))
    assert padded.get("transform") is None


@pytest.mark.parametrize("size", [(236, 160), (240, 158)])
def test_preview_maps_slight_aspect_rounding_to_the_full_grid(size):
    from ezkosdic._svg_viewer import ViewerWindow

    grid = ViewerWindow.preview(size, -5, 72, 120, 80, centres=True)
    assert grid.pixel_position((-5, 72)) == pytest.approx((0.5, 0.5))
    assert grid.pixel_position((115, -8)) == pytest.approx(
        (size[0] - 0.5, size[1] - 0.5)
    )


@pytest.mark.parametrize("size,span", [((220, 180), 220), ((280, 160), 160)])
def test_converter_without_paper_keeps_padding_uniform(size, span):
    data = converter_preview(Image.new("RGB", size, "white"), arc(math.pi / 2))
    data = data.replace(
        b"#16=PRESENTATION_SIZE(#15,#4);",
        b"#16=PRESENTATION_SIZE(#15,#17);\n#17=PLANAR_BOX('',-1.E20,-1.E20,#3);",
    )
    doc = kos.loads(data)
    root = ET.fromstring(doc.to_svg(preview_window=True))
    curve = root.find(".//{*}path[@data-entity]")
    sx, _, _, sy, _, _ = map(float, curve.get("transform")[7:-1].split())
    assert sx == sy == pytest.approx((span - 1) / span)
    assert root.get("viewBox") == "0 -80 120 80"
    other = kos.loads(data.replace(b"KOSDIC : 1.1", b"KOSDIC : 1.2"))
    plain = ET.fromstring(other.to_svg(preview_window=True))
    assert plain.find(".//{*}path[@data-entity]").get("transform") is None


@pytest.mark.parametrize(
    "label,starts", [("가", [109]), ("가가", [78, 135]), ("가   가", [45, 164])]
)
def test_live_hangul_keeps_components_and_spaces_in_source_order(label, starts):
    image = blank()
    pen = ImageDraw.Draw(image)
    for left in starts:
        # The gap inside the syllable can exceed the one between cells.
        pen.line([(left, 62), (left + 13, 62), (left + 13, 95)], "blue", width=2)
        pen.line([(left + 33, 58), (left + 33, 101)], "blue", width=2)
        pen.line([(left + 33, 80), (left + 41, 80)], "blue", width=2)
    doc = kos.loads(saved_preview(image, centered_label(label)))
    root = ET.fromstring(doc.to_svg(preview_fit=True))
    live = root.find(".//{*}text[@data-preview-fit='live']")
    assert live is not None and "".join(live.itertext()) == label
    xs = [float(t.get("x")) for t in list(live) or [live]]
    assert len(set(xs)) == len(label) and xs == sorted(xs)
    assert xs[0] == pytest.approx(100 * (starts[0] + 21 - 120) / 40)
    assert xs[-1] == pytest.approx(100 * (starts[-1] + 21 - 120) / 40)


def test_live_hangul_requires_a_clear_gap_between_syllables():
    image = blank()
    pen = ImageDraw.Draw(image)
    for left in [78, 135]:
        pen.line([(left, 62), (left + 13, 62), (left + 13, 95)], "blue", width=2)
        pen.line([(left + 33, 58), (left + 33, 101)], "blue", width=2)
        pen.line([(left + 33, 80), (left + 41, 80)], "blue", width=2)
    pen.line([(108, 80), (140, 80)], "blue")
    doc = kos.loads(saved_preview(image, centered_label("가가")))
    assert doc.to_svg(preview_fit=True) == doc.to_svg(preview_window=True)


@pytest.mark.parametrize("direction", [-1, 1])
def test_staggered_rotated_dots_share_a_phase_under_reversed_row_order(direction):
    import numpy as np

    from ezkosdic._preview_fit import PreviewFit
    from ezkosdic._svg_viewer import ViewerWindow

    # Rotated 3-4-5 triangle. The 25px repeat is (20, 15), the perpendicular
    # pitch is 20px and each row starts another 5px along the baseline.
    image = blank()
    expected = set()
    for row in range(-15, 16):
        for col in range(-15, 16):
            x = 7 + 20 * col - 8 * row
            y = 8 + 15 * col + 19 * row
            if 0 <= x < 240 and 0 <= y < 160:
                expected.add((x, y))
    for x, y in expected - {(7, 8)}:
        image.putpixel((x, 159 - y), (0, 0, 0))
    doc = dot_document(image)
    fill = next(doc.to_drawing().of_kind("fill")).geometry
    rotated = replace(
        fill.pattern_lines[0],
        angle=math.atan2(3, 4),
        offset=(-8 * direction, 19 * direction),
        dashes=(0.02, -24.98),
    )
    grid = ViewerWindow(0, 160, 1, 240, 160, thumbnail=True)
    fit = PreviewFit(grid, np.asarray(image)[:, :, 0] == 0)
    # The second family is kept at its source location. Its spacing cannot
    # explain the rotated grid, and there is no unassigned ink.
    fill = replace(
        fill,
        pattern_lines=(
            rotated,
            replace(fill.pattern_lines[1], offset=(-57.0, 0.0), dashes=(0.02, -68.98)),
        ),
    )
    bounds = (0.0, 0.0, 240.0, 160.0)
    changes = fit.hatch_phases(fill, bounds)
    assert set(changes) == {rotated.id}
    item = changes[rotated.id]
    assert replace(item, base=rotated.base) == rotated
    rendered = grid.hatch(item, bounds, lambda p: 0 <= p[0] < 240 and 0 <= p[1] < 160)
    got = {
        (round(float(x)), int(float(y)))
        for x, y in re.findall(r"M(-?[\d.]+) (-?[\d.]+)h1", rendered)
    }
    assert got == expected


def tiny_mark(second, *, radius=0.2, pen=0.4):
    body = f"""
#100=COMPOSITE_CURVE('',(#110,#111),.U.);
#101=STYLED_ITEM('Edges',(#202,#205),#100);
#104=AXIS2_PLACEMENT_2D('',#109,#2);
#109=CARTESIAN_POINT('',(60.,40.));
#110=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.T.,#112);
#111=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.T.,#113);
#112=TRIMMED_CURVE('',#114,(PARAMETER_VALUE(0.)),(PARAMETER_VALUE({math.pi})),.T.,.PARAMETER.);
#113=TRIMMED_CURVE('',#114,(PARAMETER_VALUE({second})),(PARAMETER_VALUE({second + math.pi})),.T.,.PARAMETER.);
#114=CIRCLE('',#104,{radius});
#200=CURVE_STYLE('curve style 1',#31,POSITIVE_LENGTH_MEASURE({pen}),#33);
#201=CURVE_STYLE('curve style 2',#31,POSITIVE_LENGTH_MEASURE({pen}),#33);
#202=PRESENTATION_STYLE_ASSIGNMENT((#201,#200));
#203=CURVE_STYLE('curve style 3',#31,POSITIVE_LENGTH_MEASURE({pen}),#33);
#204=CURVE_STYLE('curve style 4',#31,POSITIVE_LENGTH_MEASURE({pen}),#33);
#205=PRESENTATION_STYLE_ASSIGNMENT((#204,#203));
"""
    return kos.loads(saved_preview(blank(), body))


def test_pair_of_thick_tiny_arcs_keeps_both_source_paths():
    doc = tiny_mark(math.pi)

    def marks(svg):
        return ET.fromstring(svg).findall(".//{*}path[@data-entity]")

    original = marks(doc.to_svg())
    thumbnail = marks(doc.to_svg(preview_window=True))
    assert len(thumbnail) == len(original) == 2
    for line, mark in zip(original, thumbnail):
        assert "A0.2" in mark.get("d") == line.get("d")
        assert line.get("data-entity") == mark.get("data-entity")
        assert line.get("stroke-width") == "0.4"
        assert line.get("stroke-linecap") is None
        assert mark.get("stroke-width") == "0.5"
        assert mark.get("stroke-linecap") == "round"
    for other in (
        tiny_mark(0.0),
        tiny_mark(math.pi, pen=0.2),
        tiny_mark(math.pi, radius=2.0, pen=4.0),
    ):
        paths = marks(other.to_svg(preview_window=True))
        assert len(paths) == 2
        assert all(p.get("stroke-linecap") is None for p in paths)


VERTICAL = """
#100=POLYLINE('',(#102,#103));
#101=STYLED_ITEM('Edges',(#35),#100);
#102=CARTESIAN_POINT('',(60.,0.));
#103=CARTESIAN_POINT('',(60.,80.));
"""


@pytest.mark.parametrize("col", [119, 120])
def test_ambiguous_vertical_hairline_selects_only_a_supported_column(col):
    image = blank()
    ImageDraw.Draw(image).line((col, 0, col, 159), fill="black")
    doc = kos.loads(converter_preview(image, VERTICAL))
    original = doc.to_svg(preview_window=True)
    assert "M60 0L60 80" in original
    svg = doc.to_svg(preview_fit=True)
    root = ET.fromstring(svg)
    line = root.find(".//{*}path[@data-preview-fit='rounding']")
    assert line.get("d") == f"M{col} 0h1v160h-1Z"
    assert line.get("transform") == "matrix(0.5 0 0 -0.5 0 80)"
    assert line.get("shape-rendering") == "crispEdges"
    assert line.get("fill") == "#00ff00"
    assert root.find(".//{*}image") is None
    assert doc.to_svg(preview_window=True) == original
    assert "M60 0L60 80" in doc.to_svg()
    assert next(doc.to_paper().of_kind("line")).geometry == kos.Line((60, 0), (60, 80))


@pytest.mark.parametrize("cols", [[], [118], [119, 120], [121]])
def test_stale_or_ambiguous_image_keeps_the_unsnapped_hairline(cols):
    image = blank()
    pen = ImageDraw.Draw(image)
    for col in cols:
        pen.line((col, 0, col, 159), fill="black")
    doc = kos.loads(converter_preview(image, VERTICAL))
    assert doc.to_svg(preview_fit=True) == doc.to_svg(preview_window=True)


def test_device_strips_require_legacy_preview_and_hairline_weight():
    body = VERTICAL.replace("60.,", "30.,")
    data = converter_preview(blank(), body)
    doc = kos.loads(data)
    window = doc.to_svg(preview_window=True)
    assert "M60 0h1v160h-1Z" in window
    assert doc.to_svg(preview_fit=True) == window
    assert "M30 0L30 80" in doc.to_svg()
    fine = converter_preview(blank(), body, hairline=False).replace(
        b"MEASURE(0.25)", b"MEASURE(0.0001)"
    )
    assert "M60 0h1v160h-1Z" in kos.loads(fine).to_svg(preview_window=True)
    assert 'stroke-width="0.0001"' in kos.loads(fine).to_svg()
    assert "vector-effect" in kos.loads(data, preview=False).to_svg(preview_window=True)
    for raw in (
        saved_preview(blank(), body),
        converter_preview(blank(), body, hairline=False),
        converter_preview(Image.new("RGB", (280, 160), "white"), body),
        data.replace(b"KOSDIC : 1.1", b"KOSDIC : 1.2"),
    ):
        assert "M30 0L30 80" in kos.loads(raw).to_svg(preview_window=True)


@pytest.mark.parametrize("foot", [True, False])
def test_live_digit_bearings_require_a_clear_upright(foot):
    image = blank()
    pen = ImageDraw.Draw(image)
    pen.line([(112, 67), (123, 60), (123, 99)], "black", width=2)
    if foot:
        pen.line([(113, 99), (131, 99)], "black", width=2)
    doc = kos.loads(saved_preview(image, centered_label("1")))
    label = ET.fromstring(doc.to_svg(preview_fit=True)).find(".//{*}text")
    assert label.text == "1"
    assert label.get("data-preview-fit") == "live"
    assert label.get("font-family").startswith("Ubuntu, Noto Sans, ") is not foot
    assert "Dotum" in label.get("font-family")
    assert "Ubuntu" not in doc.to_svg(preview_window=True)
    assert "Ubuntu" not in doc.to_svg(preview_fit=True, font_map={"*": "Custom"})


@pytest.mark.parametrize("anchor", ["left", "right"])
def test_adjacent_annotation_across_the_anchor_is_not_a_character(anchor):
    image = blank()
    pen = ImageDraw.Draw(image)
    first = 120 if anchor == "left" else 64
    for x in (first, first + 30):
        pen.line([(x + 3, 67), (x + 14, 60), (x + 14, 99)], "black", width=2)
    # The third column on the other side of the anchor belongs to a
    # neighbouring label. It is fully inside a symmetric search window.
    other = 104 if anchor == "left" else 136
    pen.line((other, 60, other, 99), "black", width=2)
    body = centered_label("11").replace("middleline centre", "middleline " + anchor)
    doc = kos.loads(saved_preview(image, body))
    label = ET.fromstring(doc.to_svg(preview_fit=True)).find(".//{*}text")
    assert "".join(label.itertext()) == "11"
    assert label.get("data-preview-fit") == "live"
    assert len(label) == 2
    for span in label:
        assert span.get("font-family").startswith("Ubuntu, Noto Sans, ")
        assert (float(span.get("x")) < 0) is (anchor == "right")
    assert float(label.get("textLength")) == pytest.approx(
        sum(float(s.get("textLength")) for s in label)
    )


def fine_polygon(turn, sweep=math.tau):
    image = blank()
    segments = round(turn * abs(sweep) / math.tau)
    points = [
        (
            math.floor(120 + 26 * (239 / 120) * math.cos(theta) + 1e-8),
            math.floor(80 - 26 * (159 / 80) * math.sin(theta) + 1e-8),
        )
        for theta in (j * sweep / segments for j in range(segments + 1))
    ]
    ImageDraw.Draw(image).line(points, fill="black")
    return image


@pytest.mark.parametrize("sweep", [math.tau, math.tau / 3, -math.tau / 3])
def test_dense_arcs_keep_the_visited_cells_and_discard_repeated_vertices(sweep):
    import numpy as np

    from ezkosdic._preview_fit import PreviewFit
    from ezkosdic._svg_viewer import ViewerWindow

    # This converter takes a fixed number of steps on a partial arc too.
    vertices = []
    for i in range(601):
        angle = sweep * i / 600
        pt = (
            math.floor(120 + 26 * 239 / 120 * math.cos(angle) + 1e-8),
            math.floor(80 - 26 * 159 / 80 * math.sin(angle) + 1e-8),
        )
        if not vertices or pt != vertices[-1]:
            vertices.append(pt)
    image = blank()
    ImageDraw.Draw(image).point(vertices, "black")
    body = CIRCLE if sweep == math.tau else arc(sweep)
    doc = kos.loads(converter_preview(image, body))
    ordinary = doc.to_svg(preview_window=True)
    assert "A26 26" in ordinary
    root = ET.fromstring(doc.to_svg(preview_fit=True))
    path = root.find(".//{*}path[@data-preview-fit='subdivision']")
    assert path.get("d").count("Z") == len(vertices) - 1 < 600
    assert doc.to_svg(preview_window=True) == ordinary
    grid = ViewerWindow.preview((240, 160), 0, 80, 120, 80, centres=True)
    fit = PreviewFit(grid, np.asarray(image)[:, :, 0] == 0)
    curve = doc.to_paper(clip=False).entities[0].geometry
    assert fit.fine_curve(curve) == tuple(vertices)
    fit.remaining_arc_samples = 599
    assert fit.fine_curve(curve) is None
    assert PreviewFit(grid, np.ones_like(fit.ink)).fine_curve(curve) is None


@pytest.mark.parametrize("hole", [False, True])
def test_polygon_rim_checks_each_edge_and_preserves_even_odd_holes(hole):
    body = FILL.split("#111=CARTESIAN_POINT")[0].replace(
        "(#1,#111,#112,#113,#1)", "(#111,#112,#113,#114,#111)"
    )
    body += """
#111=CARTESIAN_POINT('',(20.,20.));
#112=CARTESIAN_POINT('',(40.,20.));
#113=CARTESIAN_POINT('',(40.,40.));
#114=CARTESIAN_POINT('',(20.,40.));
"""
    image = blank()
    pen = ImageDraw.Draw(image)
    pen.rectangle((40, 80, 80, 119), "black")
    if hole:
        body = (
            body.replace(
                "CIRCLE('',#110,1.)", "POLYLINE('',(#115,#116,#117,#118,#115))"
            )
            + """
#115=CARTESIAN_POINT('',(26.,26.));
#116=CARTESIAN_POINT('',(34.,26.));
#117=CARTESIAN_POINT('',(34.,34.));
#118=CARTESIAN_POINT('',(26.,34.));
"""
        )
        pen.rectangle((53, 92, 67, 106), "white")
    else:
        body = body.replace("(#102,#103)", "(#102)")

    doc = kos.loads(converter_preview(image, body))
    ordinary = doc.to_svg(preview_window=True)
    assert "rim" not in ordinary
    root = ET.fromstring(doc.to_svg(preview_fit=True))
    inside, rim = root.findall(".//{*}g[@clip-path]/{*}path")
    assert rim.get("data-preview-fit") == "rim"
    assert rim.get("shape-rendering") == "crispEdges"
    assert rim.get("fill-rule") is None
    assert rim.get("d").count("Z") == (8 if hole else 4)
    assert rim.get("fill") == inside.get("fill")
    assert inside.get("fill-rule") == "evenodd"
    if hole:
        assert inside.get("d").count("Z") == 2
        assert inside.get("d") in ordinary
        assert inside.get("transform") is None
    else:
        assert inside.get("d") == "M40.5 119.5L80.5 119.5L80.5 80.5L40.5 80.5Z"
        assert inside.get("transform") == rim.get("transform")
    assert doc.to_svg(preview_window=True) == ordinary
    pen.point((52, 100) if hole else (40, 100), fill="white")
    stale = kos.loads(converter_preview(image, body))
    assert stale.to_svg(preview_fit=True) == ordinary


def test_polygon_rim_requires_visible_bounded_non_degenerate_geometry():
    import numpy as np

    from ezkosdic._preview_fit import PreviewFit
    from ezkosdic._svg_viewer import ViewerWindow

    grid = ViewerWindow.preview((101, 101), 0, 100, 100, 100, centres=True)
    ink = np.zeros((101, 101), dtype=bool)
    ink[40:61, 40:61] = True
    fit = PreviewFit(grid, ink)

    def solid(*points, closed=True):
        segment = kos.Segment(1, kos.Polyline(points, closed))
        return kos.Fill(((segment,),), None, (), True, 0)

    corners = ((40, 40), (60, 40), (60, 60), (40, 60))
    for order in (corners, corners[::-1]):
        rings, clear = fit.polygon_rim(solid(*order))
        assert clear and rings[0][0] == rings[0][-1]
    assert fit.polygon_rim(solid(*corners, closed=False)) is None
    assert fit.polygon_rim(solid(*corners, (1e100, 0))) is None
    assert fit.polygon_rim(solid(*corners * 17)) is None
    assert fit.polygon_rim(solid((40, 40), (50, 40), (60, 40))) is None
    assert fit.polygon_rim(solid((44, 44), (55, 44), (55, 55))) is None
    fit.remaining_rim_samples = 8
    assert fit.polygon_rim(solid(*corners)) is None


@pytest.mark.parametrize("sweep", [math.tau, math.pi / 2, -math.pi / 2])
def test_fine_subdivision_respects_the_signed_arc_and_the_converter_grid(sweep):
    image = fine_polygon(52, sweep)
    body = arc(sweep) if sweep != math.tau else CIRCLE
    doc = kos.loads(converter_preview(image, body))
    ordinary = doc.to_svg(preview_window=True)
    assert "A26 26" in ordinary
    root = ET.fromstring(doc.to_svg(preview_fit=True))
    pen = root.find(".//{*}path[@data-preview-fit='subdivision']")
    assert pen is not None and pen.get("fill")
    assert pen.get("shape-rendering") == "crispEdges"
    assert pen.get("transform") == "matrix(0.5 0 0 -0.5 0 80)"
    assert pen.get("d").count("Z") == round(52 * abs(sweep) / math.tau)
    assert root.find(".//{*}image") is None
    if sweep != math.tau:
        assert next(doc.to_paper().of_kind("arc")).geometry.sweep == pytest.approx(
            sweep
        )
        assert pen.get("d").endswith(f"M120 {28 if sweep > 0 else 131}h7v1h-7Z")
    assert doc.to_svg(preview_window=True) == ordinary
    assert "A26 26" in doc.to_svg()
    for raw in (
        saved_preview(image, body),
        converter_preview(image, body, hairline=False),
    ):
        other = kos.loads(raw)
        assert other.to_svg(preview_fit=True) == other.to_svg(preview_window=True)


@pytest.mark.parametrize("sweep", [math.tau, math.pi / 2, -math.pi / 2])
def test_arc_fit_can_only_replace_a_dash_run_that_is_already_solid(sweep):
    image = fine_polygon(52, sweep)
    body = arc(sweep) if sweep != math.tau else CIRCLE

    def styled(dash, **opts):
        raw = converter_preview(image, body, **opts).replace(
            b"#31=PRE_DEFINED_CURVE_FONT('continuous');",
            b"#31=CURVE_STYLE_FONT('hidden',(#150));"
            + f"#150=CURVE_STYLE_FONT_PATTERN({dash},{dash / 2});".encode(),
        )
        return kos.loads(raw)

    def path(svg):
        return ET.fromstring(svg).find(".//{*}path[@data-entity]")

    short = styled(300)
    assert path(short.to_svg(preview_fit=True)).get("data-preview-fit") == "subdivision"
    # A solid saved outline must not erase the gaps in the current drawing.
    doc = styled(10)
    svg = doc.to_svg(preview_window=True)
    assert doc.to_svg(preview_fit=True) == svg
    edge = path(svg)
    assert edge.get("shape-rendering") == "crispEdges"
    assert edge.get("fill") and edge.get("stroke-dasharray") is None
    assert edge.get("d").startswith("M") and "A" not in edge.get("d")
    ordinary = path(doc.to_svg())
    assert ordinary.get("stroke-dasharray") == "10 5" and "A26 26" in ordinary.get("d")
    assert path(styled(10, hairline=False).to_svg(preview_window=True)).get(
        "stroke-dasharray"
    )


def test_converter_chain_keeps_secondary_dashes_and_source_style():
    body = VERTICAL.replace("60.,", "30.,")
    doc = kos.loads(
        converter_preview(blank(), body).replace(
            b"#31=PRE_DEFINED_CURVE_FONT('continuous');",
            b"#31=CURVE_STYLE_FONT('chain',(#150,#151));"
            b"#150=CURVE_STYLE_FONT_PATTERN(10.,2.);"
            b"#151=CURVE_STYLE_FONT_PATTERN(2.,2.);",
        )
    )
    before = doc.to_svg()
    assert 'stroke-dasharray="10 2 2 2"' in before
    svg = doc.to_svg(preview_window=True)
    node = ET.fromstring(svg).find(".//{*}path[@data-entity]")
    assert node.get("shape-rendering") == "crispEdges"
    assert node.get("d").count("Z") == 11
    assert node.get("stroke-dasharray") is None
    assert doc.to_svg() == before


@pytest.mark.parametrize("count", [16, 20, 28])
def test_alternate_converter_prefers_a_supported_subpixel_circle(count):
    # The 16-gon deviates by just under one pixel. The looser proximity
    # test for coarse facets can also accept a smaller polygon.
    raw = converter_preview(fine_polygon(count), CIRCLE).replace(
        "KOSDIC변환기".encode(), b"KOSCAD"
    )
    doc = kos.loads(raw)
    node = ET.fromstring(doc.to_svg(preview_fit=True)).find(".//{*}path[@data-entity]")
    assert node.get("data-preview-fit") == "subdivision"
    assert node.get("d").count("Z") == count
    assert "A26 26" in doc.to_svg(preview_window=True)
    assert next(doc.to_paper().of_kind("circle")).geometry.radius == 26


def test_conflicting_converter_records_disable_device_grid():
    raw = converter_preview(fine_polygon(52), CIRCLE).replace(
        b"ENDSEC;", "!DA('변환소프트웨어명','Unknown','2','');\nENDSEC;".encode(), 1
    )
    doc = kos.loads(raw)
    path = ET.fromstring(doc.to_svg(preview_fit=True)).find(".//{*}path[@data-entity]")
    assert path.get("transform") is None
    assert "A26 26" in path.get("d")


def test_fine_subdivision_needs_visible_edge_support_and_a_budget():
    import numpy as np

    from ezkosdic._preview_fit import PreviewFit
    from ezkosdic._svg_viewer import ViewerWindow

    grid = ViewerWindow.preview((240, 160), 0, 80, 120, 80, centres=True)
    circle = kos.Circle((60, 40), 26)
    ink = np.asarray(fine_polygon(52))[:, :, 0] == 0
    fit = PreviewFit(grid, ink)
    points = fit.fine_curve(circle)
    assert points[0] == points[-1] and len(points) == 53
    fit.remaining_arc_samples = 1
    assert fit.fine_curve(circle) is None
    assert fit.remaining_arc_samples == 1
    for other in (
        np.ones_like(ink),
        np.roll(ink, 7, axis=0),
        ink & (np.arange(240) < 120),
    ):
        assert PreviewFit(grid, other).fine_curve(circle) is None


@pytest.mark.parametrize(
    ("extra", "middle"),
    [
        ([], ""),
        ([(11, 10)], "M11 21.5h1"),
        ([(10, 11)], "M10 20.5h1"),
        ([(11, 10), (10, 11)], ""),
    ],
)
def test_diagonal_hatch_dot_connects_only_an_unambiguous_corner(extra, middle):
    import numpy as np

    from ezkosdic._preview_fit import PreviewFit
    from ezkosdic._svg_viewer import ViewerWindow

    grid = ViewerWindow(0, 32, 1, 32, 32, thumbnail=True)
    ink = np.zeros((32, 32), dtype=bool)
    for x, y in [(10, 10), (11, 11), *extra]:
        ink[y, x] = True
    fit = PreviewFit(grid, ink)
    fill = next(dot_document(blank()).to_drawing().of_kind("fill")).geometry
    line = replace(
        fill.pattern_lines[0],
        base=(10.97, 21.03),
        angle=-math.pi / 4,
        offset=(0, 100),
        dashes=(0.1, -49.9),
    )
    bounds = (0, 0, 32, 32)
    ends = "M10 21.5h1M11 20.5h1"
    assert grid.hatch(line, bounds) == ends
    assert (
        grid.hatch(line, bounds, corner=fit.dot_corner)
        == "M10 21.5h1" + middle + "M11 20.5h1"
    )
    assert grid.hatch(line, bounds, lambda p: False, fit.dot_corner) == ""
    ink[10, 10] = False
    assert grid.hatch(line, bounds, corner=fit.dot_corner) == ends
    assert fit.dot_corner((-0.5, 21.5), (0.5, 20.5)) is None


@pytest.mark.parametrize("bridge", [False, True])
def test_bigfont_independent_heights_require_separated_ink(tmp_path, bridge):
    pytest.importorskip("ezdxf")
    from test_shx import korean

    # Two independent uprights in a single CP949 glyph, both height 100.
    mark = bytes([0, 8, 0, 100, 2, 8, 90, 156, 1, 8, 0, 100, 2, 8, 30, 156, 0])
    font = korean(tmp_path / "column.shx", mark=mark)
    image = blank()
    pen = ImageDraw.Draw(image)
    for col, top in [(96, 66), (136, 61)]:
        pen.line((col, top, col, 99), fill="black", width=3)
    if bridge:
        pen.line((96, 80, 136, 80), fill="black", width=3)
    doc = kos.loads(saved_preview(image, centered_label("한")))
    normal = ET.fromstring(doc.to_svg(preview_window=True, shx_fonts=font))
    assert normal.find(".//{*}g[@aria-label='한']/{*}use") is not None
    root = ET.fromstring(doc.to_svg(preview_fit=True, shx_fonts=font))
    label = root.find(".//{*}g[@data-preview-fit='lettering']")
    assert label.get("aria-label") == label.findtext("{*}title") == "한"
    paths = label.findall("{*}path")
    if bridge:
        assert not paths and label.find("{*}use") is not None
        return
    assert [path.get("d") for path in paths] == ["M0 0L0 1", "M0.9 0L0.9 1"]
    scales = [
        list(map(float, path.get("transform").split("scale(")[1][:-1].split()))
        for path in paths
    ]
    assert scales[0][0] == scales[1][0]
    assert 3 < 40 * (scales[1][1] - scales[0][1]) < 7
    pens = [
        float(p.get("stroke-width")) * math.sqrt(sx * sy)
        for p, (sx, sy) in zip(paths, scales)
    ]
    assert pens[0] == pytest.approx(pens[1])
    assert label.find("{*}use") is None


def test_heavy_spaced_heading_keeps_rows_touching_the_normal_search_boundary():
    image = blank()
    pen = ImageDraw.Draw(image)
    for j in range(5):
        x = 52 + 28 * j
        pen.rectangle((x, 68, x + 12, 82), outline="black", width=2)
    value = "가   나   다   라   마"
    body = lettering(
        value,
        font="dotum.ttf",
        height=6.0,
        width=5.4,
        spacing=1.79928,
        align="baseline left",
        extent=66.66,
    ).replace("15.,14.", "26.,40.")
    doc = kos.loads(saved_preview(image, body))
    label = ET.fromstring(doc.to_svg(preview_fit=True)).find(
        ".//{*}text[@data-preview-fit='live']"
    )
    assert label is not None
    assert "".join(label.itertext()) == value
    centers = [52 + float(s.get("x")) * 0.12 for s in label if s.text != " "]
    assert centers == pytest.approx([58.5 + 28 * i for i in range(5)], abs=0.1)


def test_large_proportional_uprights_keep_the_anchor_and_support_explicit_faces():
    body = (
        centered_label("P")
        .replace("dotum.ttf", "Dotum.ttf")
        .replace("middleline centre", "baseline left")
    )
    doc = kos.loads(saved_preview(blank(), body))
    normal = ET.fromstring(doc.to_svg()).find(".//{*}text")
    label = ET.fromstring(doc.to_svg(preview_window=True)).find(".//{*}text")
    assert normal.text == label.text == "P"
    assert label.get("text-anchor") == "start"
    assert label.get("transform").endswith("translate(-2.75 0) scale(1.06 1)")
    assert label.get("font-family").startswith("Noto Sans CJK KR Light, Dotum, ")
    assert "CJK KR Light" not in normal.get("font-family")
    assert "CJK KR Light" not in doc.to_svg(
        preview_window=True, font_map={"*": "Mapped Face"}
    )


@pytest.mark.parametrize(
    ("color", "match"), [("red", True), ("black", False), ("purple", False)]
)
def test_matching_text_color_can_separate_a_touching_frame(color, match):
    image = blank()
    pen = ImageDraw.Draw(image)
    pen.line((0, 59, 239, 59), "black")
    for x in (108, 126):
        pen.line((x, 60, x, 99), color, width=3)
    pen.line((108, 80, 126, 80), color, width=3)
    doc = kos.loads(saved_preview(image, centered_label("H")))
    label = ET.fromstring(doc.to_svg(preview_fit=True)).find(".//{*}text")
    assert label.text == "H" and label.get("fill") == "red"
    assert (label.get("data-preview-fit") == "live") is match


@pytest.mark.parametrize("weight", [1, 3])
def test_hairline_face_requires_a_measured_thin_capital(weight):
    image = blank()
    pen = ImageDraw.Draw(image)
    pen.line(
        [(102, 109), (102, 50), (139, 50), (139, 80), (102, 80)], "red", width=weight
    )
    body = lettering(
        "P", font="dotum.ttf", height=30.0, width=30.0, spacing=9.996, extent=20.0
    ).replace("15.,14.", "60.,40.")
    doc = kos.loads(saved_preview(image, body))
    label = ET.fromstring(doc.to_svg(preview_fit=True)).find(".//{*}text")
    assert label.text == "P"
    assert label.get("font-family").startswith("Lato, ") is (weight == 1)
    assert "Lato" not in doc.to_svg(preview_window=True)


@pytest.mark.parametrize(
    "geometry,command",
    [
        ("ELLIPSE('',#3,12.,9.)", "A"),
        ("BEZIER_CURVE('',2,(#1,#102,#103),.UNSPECIFIED.,.F.,.F.)", "Q"),
    ],
)
def test_device_grid_preserves_elliptical_and_bezier_commands(geometry, command):
    body = f"""
#100={geometry};
#101=STYLED_ITEM('Edges',(#35),#100);
#102=CARTESIAN_POINT('',(20.,10.));
#103=CARTESIAN_POINT('',(30.,0.));
"""
    doc = kos.loads(converter_preview(blank(), body))
    ordinary, preview = [
        ET.fromstring(doc.to_svg(**mode)).find(".//{*}path[@data-entity]")
        for mode in ({}, {"preview_window": True})
    ]
    assert command in preview.get("d")
    assert ordinary.get("d") == preview.get("d")
    assert ordinary.get("transform") is None
    assert preview.get("transform").startswith("matrix(")
    assert preview.get("shape-rendering") == "crispEdges"


@pytest.mark.parametrize("dashes", [None, (3.0, 5.0)])
def test_device_hatch_paths_share_a_paper_clip_and_preserve_the_repeat(dashes):
    data = converter_preview(blank(), SAND)
    if dashes:
        data = data.replace(
            b"#31=PRE_DEFINED_CURVE_FONT('continuous');",
            b"#31=CURVE_STYLE_FONT('dashes',(#150));#150=CURVE_STYLE_FONT_PATTERN(3.,5.);",
        )
    doc = kos.loads(data)
    paper = doc.to_paper()
    before = doc.to_svg()
    root = ET.fromstring(doc.to_svg(preview_window=True))
    (mask,) = root.findall(".//{*}clipPath[@id='hatch0']/{*}path")
    assert mask.get("clip-rule") == "evenodd" and mask.get("transform") is None
    marks = root.findall(".//{*}g[@clip-path='url(#hatch0)']/{*}path")
    assert len(marks) == 2
    for mark in marks:
        assert mark.get("transform") == "matrix(0.5 0 0 -0.5 0 80)"
        assert mark.get("shape-rendering") == "crispEdges"
        assert mark.get("fill-rule") is None and mark.get("stroke") is None
        assert mark.get("d").count("Z") >= 8
    assert doc.to_svg(preview_fit=True) == doc.to_svg(preview_window=True)
    assert doc.to_svg() == before
    assert (
        next(doc.to_paper().of_kind("fill")).geometry
        == next(paper.of_kind("fill")).geometry
    )


@pytest.mark.parametrize("value", ["T/R", "R", "1/2"])
def test_large_live_symbols_use_narrow_separators_only_between_capitals(value):
    doc = kos.loads(saved_preview(blank(), centered_label(value)))
    svg = ET.fromstring(doc.to_svg(preview_window=True))
    label = svg.find(".//{*}text")
    assert "".join(label.itertext()) == value
    if value == "R":
        assert label.get("font-family").startswith("Noto Sans CJK KR Light, ")
    else:
        first, slash, last = label
        if value == "T/R":
            assert float(slash.get("textLength")) == pytest.approx(0.65 * 66.66)
            assert last.get("y") == first.get("y") == label.get("y")
            assert float(slash.get("y")) == float(label.get("y")) - 8
        else:
            assert slash.get("textLength") == first.get("textLength")
            assert slash.get("y") is None
    assert "Noto Sans CJK KR Light" not in doc.to_svg()
    mapped = doc.to_svg(preview_window=True, font_map={"*": "My Face"})
    assert "My Face" in mapped and "<tspan" not in mapped


def test_preview_disk_uses_its_own_geometry_even_when_the_image_is_blank():
    from kosdic_data import FILL

    body = (
        FILL.replace("(#102,#103)", "(#103)")
        .replace("2.,2.", "60.,40.")
        .replace("#110,1.", "#110,0.1")
    )
    raw = converter_preview(blank(), body)
    doc = kos.loads(raw)
    (area,) = doc.to_paper().of_kind("fill")
    assert area.geometry.loops[0][0].geometry == kos.Circle((60, 40), 0.1)
    preview = doc.to_svg(preview_window=True)
    assert doc.to_svg(preview_fit=True) == preview
    node = ET.fromstring(preview).find(".//{*}path[@data-entity='100']")
    assert node.get("fill") == "#00ff00" and node.get("shape-rendering") == "crispEdges"
    assert set(node.get("d")[:-1].split("Z")) == {"M119 79h2v1h-2", "M119 80h2v1h-2"}
    for svg in (
        doc.to_svg(),
        doc.to_svg(viewer_size=(240, 160)),
        kos.loads(raw, preview=False).to_svg(preview_window=True),
        kos.loads(saved_preview(blank(), body)).to_svg(preview_window=True),
    ):
        assert "A0.1 0.1" in svg


@pytest.mark.parametrize("connected", [False, True])
def test_adjacent_digit_columns_need_a_break_between_strokes(connected):
    image = blank()
    draw = ImageDraw.Draw(image)
    # The foot of the 2 ends in the column just before the crossbar of the 4.
    draw.line(
        [(99, 67), (105, 59), (114, 59), (119, 65), (119, 72), (99, 99), (120, 99)],
        "red",
    )
    draw.line([(121, 87), (135, 60), (135, 99)], "red")
    draw.line([(121, 87), (141, 87)], "red")
    if connected:
        draw.line([(120, 99), (121, 87)], "red")
    doc = kos.loads(saved_preview(image, centered_label("24")))
    svg = doc.to_svg(preview_fit=True)
    node = ET.fromstring(svg).find(".//{*}text")
    assert "".join(node.itertext()) == "24"
    if connected:
        assert svg == doc.to_svg(preview_window=True)
    else:
        assert node.get("data-preview-fit") == "live"
        assert [float(el.get("x")) for el in node] == pytest.approx([-25, 28.75])


def r15_preview(body, image=None):
    index = """!Drawing_Index_Information();
!DI('도면작성소프트웨어명','AutoCAD','1','');
!DI('도면작성소프트웨어버전','R15(2002)','2','');
""".encode()
    return converter_preview(image or blank(), body).replace(
        b"ENDSEC;", index + b"ENDSEC;", 1
    )


def elliptical_arc(sweep):
    body = CIRCLE if sweep == math.tau else arc(sweep)
    return body.replace("CIRCLE('',#110,26.)", "ELLIPSE('',#110,25.,17.)")


def test_outermost_stroke_can_extend_only_a_full_sheet_mask_by_one_pixel():
    image = blank()
    pen = ImageDraw.Draw(image)
    pen.line((0, 75, 0, 86), "black")
    pen.line((239, 80, 239, 81), "black")
    # The edges of the sheet project just inside columns 1 and 238.
    body = elliptical_arc(math.tau).replace("(60.,40.)", "(24.9,40.)")
    data = (
        converter_preview(image, body)
        .replace(b"'0,0','4'", b"'-0.3,-0.2','4'")
        .replace(b"'120,80','5'", b"'120.3,80.2','5'")
        .replace(b"'120','1'", b"'120.6','1'")
        .replace(b"'80','2'", b"'80.4','2'")
    )
    doc = kos.loads(data)

    def bounds(svg):
        poly = ET.fromstring(svg).find(".//{*}clipPath[@id='window0']/{*}polygon")
        return [float(v) for v in poly.get("points").split()]

    before = doc.to_svg(preview_window=True)
    after = doc.to_svg(preview_fit=True)
    expected = bounds(before)
    assert expected[0] == pytest.approx(0.2025)
    expected[0] = expected[6] = -0.3
    assert bounds(after) == pytest.approx(expected)
    assert 'data-preview-fit="boundary"' in after
    assert doc.to_svg(preview_window=True) == before
    assert "data-preview-fit" not in doc.to_svg()
    assert "clipPath" not in doc.to_svg(preview_fit=True, clip=False)
    partial = kos.loads(
        data.replace(
            b"#16=PRESENTATION_SIZE(#15,#4);",
            b"#16=PRESENTATION_SIZE(#15,#111);#111=PLANAR_BOX('',125.,85.,#3);",
        )
    )
    assert partial.to_svg(preview_fit=True) == partial.to_svg(preview_window=True)


def test_supported_outer_rows_keep_wider_margins_and_unscaled_windows():
    import numpy as np

    from ezkosdic._preview_fit import PreviewFit
    from ezkosdic._svg_viewer import ViewerWindow

    ink = np.zeros((100, 100), dtype=bool)
    ink[[0, -1], 40:50] = True
    ink[40:50, [0, -1]] = True
    grid = ViewerWindow.preview((100, 100), 0, 100, 100, 100, centres=True)
    mask = ((2, 1), (99, 1), (99, 99), (2, 99))
    assert PreviewFit(grid, ink).sheet_mask(mask) == (
        (2, 0),
        (100, 0),
        (100, 100),
        (2, 100),
    )
    grid.pixel_scale = (1.0, 1.0)
    assert PreviewFit(grid, ink).sheet_mask(mask) == mask


@pytest.mark.parametrize("sweep", [math.tau, math.pi / 2, -math.pi / 2])
def test_r15_elliptical_hairlines_keep_odd_counts_and_signed_endpoints(sweep):
    body = elliptical_arc(sweep)
    doc = kos.loads(r15_preview(body))
    svg = doc.to_svg(preview_window=True)
    node = ET.fromstring(svg).find(".//{*}path[@data-entity]")
    assert "data-preview-fit" not in svg
    assert node.get("shape-rendering") == "crispEdges"
    assert node.get("d").count("Z") == (51 if sweep == math.tau else 13)
    if sweep != math.tau:
        assert node.get("d").endswith(f"M120 {46 if sweep > 0 else 113}h7v1h-7Z")
    assert doc.to_svg(preview_fit=True) == svg
    assert "A25 17" in doc.to_svg()
    assert "A25 17" in doc.to_svg(viewer_size=(240, 160))
    for data in (
        converter_preview(blank(), body),
        r15_preview(body).replace(b"MEASURE(0.)", b"MEASURE(1.)"),
        r15_preview(body).replace(
            b"#31=PRE_DEFINED_CURVE_FONT('continuous');",
            b"#31=CURVE_STYLE_FONT('hidden',(#150));"
            b"#150=CURVE_STYLE_FONT_PATTERN(4.,2.);",
        ),
    ):
        assert "A25 17" in kos.loads(data).to_svg(preview_window=True)


@pytest.mark.parametrize(
    "sweep, count",
    [(math.tau, 63), (math.tau, 194), (math.pi / 2, 17), (-math.pi / 2, 17)],
)
def test_ellipse_fit_requires_evidence_along_the_source_curve(sweep, count):
    image = blank()
    points = [
        (
            math.floor(120 + 25 * 239 / 120 * math.cos(t) + 1e-8),
            math.floor(80 - 17 * 159 / 80 * math.sin(t) + 1e-8),
        )
        for t in (j * sweep / count for j in range(count + 1))
    ]
    ImageDraw.Draw(image).line(points if sweep > 0 else points[::-1], "black")
    body = elliptical_arc(sweep)
    doc = kos.loads(converter_preview(image, body))
    source = doc.to_paper(clip=False)
    ordinary = doc.to_svg(preview_window=True)
    assert "A25 17" in ordinary
    root = ET.fromstring(doc.to_svg(preview_fit=True))
    path = root.find(".//{*}path[@data-preview-fit='subdivision']")
    assert path.get("d").count("Z") == count
    assert root.find(".//{*}image") is None
    assert doc.to_svg(preview_window=True) == ordinary
    assert doc.to_paper(clip=False) == source
    assert next(source.of_kind("ellipse")).geometry.sweep == pytest.approx(sweep)
    for data in (
        converter_preview(polygon(8), body),
        converter_preview(image, body, hairline=False),
        converter_preview(image, body).replace(
            b"#31=PRE_DEFINED_CURVE_FONT('continuous');",
            b"#31=CURVE_STYLE_FONT('hidden',(#150));"
            b"#150=CURVE_STYLE_FONT_PATTERN(4.,2.);",
        ),
    ):
        other = kos.loads(data)
        assert other.to_svg(preview_fit=True) == other.to_svg(preview_window=True)


@pytest.mark.parametrize("sweep", [math.pi / 2, -math.pi / 2, math.tau])
def test_r15_estimates_a_quadrant_step_without_reading_image_content(sweep):
    body = CIRCLE if sweep == math.tau else arc(sweep)
    doc = kos.loads(r15_preview(body))
    expected = doc.to_svg(preview_window=True)
    assert "data-preview-fit" not in expected
    node = ET.fromstring(expected).find(".//{*}path[@data-entity]")
    # At this scale a 12-step quadrant exceeds 0.1 pixel of sagitta.
    assert node.get("d").count("Z") == (52 if sweep == math.tau else 13)
    if sweep != math.tau:
        assert node.get("d").endswith(f"M120 {28 if sweep > 0 else 131}h7v1h-7Z")
    assert doc.to_svg(preview_fit=True) == expected
    assert "A26 26" in doc.to_svg()
    assert "A26 26" in doc.to_svg(viewer_size=(240, 160))
    other = kos.loads(r15_preview(body, fine_polygon(28)))
    assert other.to_svg(preview_window=True) == expected
    if sweep == math.tau:
        fitted = ET.fromstring(other.to_svg(preview_fit=True))
        pen = fitted.find(".//{*}path[@data-preview-fit='subdivision']")
        assert pen is not None and pen.get("d").count("Z") == 28


@pytest.mark.parametrize(
    ("turn", "sweep"),
    [
        (160, math.tau),
        (168, math.tau),
        (196, math.tau),
        (192, math.pi),
        (192, -math.pi),
    ],
)
def test_fine_saved_curves_can_exceed_the_default_quadrant_resolution(turn, sweep):
    body = CIRCLE if sweep == math.tau else arc(sweep)
    doc = kos.loads(r15_preview(body, fine_polygon(turn, sweep)))
    plain = ET.fromstring(doc.to_svg(preview_window=True))
    fitted = ET.fromstring(doc.to_svg(preview_fit=True))
    normal = plain.find(".//{*}path[@data-entity]")
    chosen = fitted.find(".//{*}path[@data-preview-fit='subdivision']")
    assert normal.get("d").count("Z") == round(52 * abs(sweep) / math.tau)
    assert chosen.get("d").count("Z") == round(turn * abs(sweep) / math.tau)
    assert "A26 26" in doc.to_svg()


def test_r15_circle_heuristic_requires_the_recorded_source_and_converter():
    raw = r15_preview(CIRCLE)
    for data in (
        raw.replace(b"AutoCAD", b"Unspecified"),
        raw.replace(b"R15(2002)", b"R16(2004,2006)"),
        raw.replace("KOSDIC변환기".encode(), b"KOSCAD"),
        raw.replace(
            b"ENDSEC;",
            "!DI('도면작성소프트웨어버전','Other','3','');\nENDSEC;".encode(),
            1,
        ),
    ):
        assert "A26 26" in kos.loads(data).to_svg(preview_window=True)
