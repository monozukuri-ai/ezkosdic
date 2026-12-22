"""Named start and end widths belong to each polyline edge."""

import math
import re
import runpy
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from kosdic_data import scene

import ezkosdic as kos


def edges(
    widths=((0.0, 2.0), (0.0, 0.0)),
    *,
    scale="1.,1.",
    reverse=False,
    arc=False,
    label="curve style",
    references=None,
):
    body = """
#102=CARTESIAN_POINT('',(10.,0.));
#103=CARTESIAN_POINT('',(10.,10.));
#104=AXIS2_PLACEMENT_2D('',#103,#2);
"""
    if arc:
        body += """
#100=COMPOSITE_CURVE('',(#110),.U.);
#110=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.T.,#111);
#111=TRIMMED_CURVE('',#112,(PARAMETER_VALUE(0.)),(PARAMETER_VALUE(1.5707963267948966)),.T.,.PARAMETER.);
#112=CIRCLE('',#104,5.);
"""
    elif len(widths) == 1:
        body += "#100=POLYLINE('',(#1,#102));\n"
    else:
        body += "#100=POLYLINE('',(#1,#102,#103));\n"
    ids = []
    for i, pair in enumerate(widths):
        first = 200 + 3 * i
        for j, width in enumerate(pair):
            index = 2 * i + j + 1
            body += f"#{first + j}=CURVE_STYLE('{label} {index}',#31,POSITIVE_LENGTH_MEASURE({width}),#33);\n"
        body += (
            f"#{first + 2}=PRESENTATION_STYLE_ASSIGNMENT((#{first + 1},#{first}));\n"
        )
        ids.append(f"#{first + 2}")
    if reverse:
        ids.reverse()
    body += f"#101=STYLED_ITEM('Edges',({references or ','.join(ids)}),#100);\n"
    return kos.loads(scene(body, scale=scale))


def paths(doc, **kwargs):
    return ET.fromstring(doc.to_svg(**kwargs)).findall(".//{*}path[@data-entity]")


def test_read_ordered_widths_and_render_the_thin_tail():
    doc = edges(reverse=True)
    source = doc.to_paper().entities[0].source
    assert source.style_ids == (205, 202)
    assert source.segment_widths == ((0, 2), (0, 0))
    for opts in ({}, {"viewer_size": (480, 320)}):
        tip, tail = paths(doc, **opts)
        assert tip.get("d") == "M0 0L10 1L10 -1L0 0Z"
        assert tip.get("fill") == "red"
        assert tail.get("d") == "M10 0L10 10"
        assert tail.get("vector-effect") == "non-scaling-stroke"


def test_wide_edges_are_projected_across_the_original_direction():
    doc = edges([(3.0, 0.0)], scale="2.,4.")
    (tip,) = paths(doc)
    assert tip.get("d") == "M0 6L20 0L20 0L0 -6Z"
    # A negative insertion scale changes the axis but not the width.
    doc = edges([(2.0, 2.0)], scale="-2.,2.")
    (line,) = paths(doc, viewer_size=(480, 320))
    assert line.get("d") == "M0 0L-20 0"
    assert float(line.get("stroke-width")) == 4


def test_tapered_dashes_retain_both_widths_and_do_not_expand_per_dash():
    from test_svg import dashed

    doc = dashed(edges().stp_bytes, 2.0, 1.0)
    root = ET.fromstring(doc.to_svg())
    first, second = root.findall(".//{*}path[@data-entity]")
    assert first.get("clip-path") == "url(#width0-0)"
    assert first.get("stroke-width") == "2"
    assert first.get("stroke-dasharray") == "2 1"
    assert first.get("stroke-dashoffset") == "0.5"
    clip = root.find(".//{*}clipPath[@id='width0-0']/{*}path")
    assert clip.get("d") == "M0 0L10 1L10 -1L0 0Z"
    assert second.get("clip-path") is None
    assert second.get("stroke-dasharray") == "2 1"
    assert doc.to_paper().entities[0].source.segment_widths == ((0, 2), (0, 0))
    dense = dashed(edges().stp_bytes, 1e-5, 1e-5)
    assert len(paths(dense)) == 2


def test_scaled_dashed_taper_keeps_local_pen_and_paper_dash_lengths():
    from test_svg import dashed

    doc = dashed(edges([(0.0, 2.0)], scale="2.,4.").stp_bytes, 2.0, 1.0)
    for svg in (doc.to_svg(), doc.to_svg(viewer_size=(480, 320))):
        root = ET.fromstring(svg)
        line = root.find(".//{*}path[@data-entity]")
        assert line.get("d") == "M0 0L20 0"
        assert line.get("stroke-dasharray") == "2 1"
        assert line.get("transform") == "matrix(1 0 0 4 0 0)"
        assert float(line.get("stroke-width")) == 2
        assert root.find(".//{*}clipPath[@id='width0-0']/{*}path").get("d") == (
            "M0 0L20 1L20 -1L0 0Z"
        )


@pytest.mark.parametrize("scale", ["1.,1.", "2.,3.", "-2.,3."])
def test_dashed_arc_uses_a_curved_clip_for_the_taper(scale):
    from test_svg import dashed

    doc = dashed(edges([(2.0, 0.0)], scale=scale, arc=True).stp_bytes)
    root = ET.fromstring(doc.to_svg(clip=False))
    (path,) = root.findall(".//{*}path[@data-entity]")
    assert path.get("stroke-dasharray") == "0.5 0.25"
    assert "A" in path.get("d")
    assert path.get("clip-path") == "url(#width0-0)"
    assert (path.get("transform") is None) == (scale == "1.,1.")
    (mask,) = root.findall(".//{*}clipPath")
    assert "C" in mask.find("{*}path").get("d")


@pytest.mark.parametrize(
    ("scale", "start", "top"),
    [
        ("1.,1.", (16, 10), (10, 15)),
        ("2.,3.", (32, 30), (20, 45)),
    ],
)
def test_tapered_bulge_has_exact_outer_and_inner_endpoints(scale, start, top):
    doc = edges([(2.0, 0.0)], arc=True, scale=scale)
    (arc,) = paths(doc)
    path = arc.get("d")
    assert path.endswith("Z") and "C" in path
    assert tuple(map(float, path[1:].split("C")[0].split())) == pytest.approx(start)
    assert tuple(map(float, path.split("L")[1].split("C")[0].split())) == pytest.approx(
        top
    )
    assert arc.get("fill") == "red"
    assert arc.get("data-entity") == "111"


@pytest.mark.parametrize(
    "options",
    [
        {"label": "misc"},
        {"references": "#202"},
        {"references": "#202,#202"},
        {"widths": [(-1.0, 4.0)]},
    ],
)
def test_unrelated_ambiguous_or_inherited_styles_are_not_tapers(options):
    doc = edges(**options)
    assert not doc.to_paper().entities[0].source.segment_widths
    (path,) = paths(doc)
    assert re.match(r"^M0 0L10 0", path.get("d"))
    assert path.get("fill") == "none"


def cropped(doc, width, height):
    data = doc.stp_bytes.replace(b"120.,80.", f"{width}.,{height}.".encode())
    return kos.loads(data)


def test_clipping_interpolates_widths_and_preserves_unclipped_values():
    doc = cropped(edges([(0.0, 4.0)]), 6, 8)
    assert doc.to_drawing().entities[0].source.segment_widths == ((0, 4),)
    assert doc.to_paper(clip=False).entities[0].source.segment_widths == ((0, 4),)
    assert doc.to_paper().entities[0].source.segment_widths == ((0, 2.4),)
    doc = cropped(edges([(2.0, 0.0), (2.0, 4.0)]), 10, 5)
    assert doc.to_paper().entities[0].source.segment_widths == ((2, 0), (2, 3))
    doc = cropped(doc, 10, 5)
    # The output uses the whole uncut trapezoid under an SVG mask.
    root = ET.fromstring(doc.to_svg())
    assert root.find(".//{*}g[@clip-path]") is not None
    assert len(paths(doc)) == 2


def test_clipped_arc_interpolates_along_the_sweep():
    import math

    doc = cropped(edges([(0.0, 4.0)], arc=True), 13, 20)
    (part,) = doc.to_paper().entities
    assert part.geometry.start_angle == pytest.approx(math.acos(3 / 5))
    assert part.source.segment_widths[0] == pytest.approx(
        (8 * math.acos(3 / 5) / math.pi, 4)
    )


def test_closed_polygon_retains_edge_widths_around_the_seam():
    doc = edges([(0.0, 2.0), (3.0, 4.0), (10.0, 0.0)])
    doc = kos.loads(doc.stp_bytes.replace(b"(#1,#102,#103)", b"(#1,#102,#103,#1)"))
    (edge,) = cropped(doc, 5, 10).to_paper().entities
    assert edge.geometry.points == ((5, 5), (0, 0), (5, 0))
    assert edge.source.segment_widths == ((5, 0), (0, 1))


def test_failed_member_must_not_shift_widths_to_the_next_edge():
    doc = edges([(0.0, 2.0)], arc=True)
    doc = kos.loads(
        doc.stp_bytes.replace(
            b"#100=COMPOSITE_CURVE('',(#110),",
            b"#115=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.T.,#104);\n"
            b"#100=COMPOSITE_CURVE('',(#115,#110),",
        )
    )
    drawing = doc.to_drawing()
    assert drawing.skipped_count == 1
    assert not drawing.entities[0].source.segment_widths


def read_dxf(doc, **options):
    import io

    pytest.importorskip("cad2d_ir")
    ezdxf = pytest.importorskip("ezdxf")
    result = doc.to_ir(**options)
    dx = ezdxf.read(io.StringIO(result.to_dxf().data.decode("utf-8")))
    report = dx.audit()
    assert not report.errors and not report.fixes
    (entity,) = dx.query("LWPOLYLINE")
    assert entity.dxf.lineweight == 0 and not entity.dxf.const_width
    return entity


@pytest.mark.parametrize(
    ("space", "blocks", "size"),
    [
        ("model", True, 2),
        ("model", False, 8),
        ("paper", True, 8),
        ("layout", True, 2),
        ("layout", False, 8),
    ],
)
def test_dxf_applies_width_across_each_edge_exactly_once(space, blocks, size):
    doc = edges([(0.0, 2.0), (4.0, 1.0)], scale="2.,4.")
    entity = read_dxf(doc, space=space, preserve_blocks=blocks)
    scale = 1 if blocks and space != "paper" else 2
    assert entity.get_points("se") == [(0, size), (4 * scale, scale), (0, 0)]


def test_dxf_uses_new_width_at_the_camera_edge():
    doc = cropped(edges([(0.0, 4.0)]), 6, 8)
    entity = read_dxf(doc, space="paper")
    assert entity.get_points("xyse") == [(0, 0, 0, 2.4), (6, 0, 0, 0)]


def test_dxf_arc_retains_signed_bulge_and_end_widths():
    import math

    doc = edges([(1.0, 0.0)], arc=True, scale="-2.,2.")
    entity = read_dxf(doc, preserve_blocks=False)
    start, end = entity.get_points("xyseb")
    assert start == pytest.approx((-30, 20, 2, 0, -math.tan(math.pi / 8)))
    assert end == pytest.approx((-20, 30, 0, 0, 0))


def test_dxf_closed_last_edge_uses_last_vertex():
    doc = edges([(1.0, 2.0), (3.0, 4.0), (10.0, 0.0)])
    doc = kos.loads(doc.stp_bytes.replace(b"(#1,#102,#103)", b"(#1,#102,#103,#1)"))
    entity = read_dxf(doc)
    assert entity.closed
    assert entity.get_points("se") == [(1, 2), (3, 4), (10, 0)]


def test_unequal_scale_of_an_arc_preserves_widths_in_source_metadata():
    doc = edges([(1.0, 0.0)], arc=True, scale="3.,2.")
    result = doc.to_ir(preserve_blocks=False, validate=False)
    (row,) = result.document["entities"]
    assert row["kind"] == "ELLIPSE"
    assert row["source"]["metadata"]["segment_widths"] == [[1, 0]]
    assert result.statistics.approximated == 1


def test_invalid_metadata_cannot_change_an_unrelated_dxf_edge():
    pytest.importorskip("cad2d_ir")
    result = edges().to_ir(preserve_blocks=False)
    (row,) = result.document["entities"]
    row["metadata"]["kosdic"]["segment_widths"].pop()
    with pytest.raises(ValueError, match="width count"):
        result.to_dxf()


def reversed_composite(widths=((0.0, 0.0),) * 3):
    return (
        edges(widths)
        .stp_bytes.replace(b"KOSDIC : 1.2", b"KOSDIC : 1.1")
        .replace(
            b"#100=POLYLINE('',(#1,#102,#103));",
            b"""#100=COMPOSITE_CURVE('',(#401,#402,#403,#401),.U.);
#401=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.F.,#405);
#402=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.F.,#406);
#403=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.F.,#407);
#405=POLYLINE('',(#1,#102));
#406=POLYLINE('',(#102,#103));
#407=POLYLINE('',(#103,#103));""",
        )
    )


def test_koscad_placeholder_has_one_explicitly_diagnosed_closing_edge():
    data = reversed_composite()
    doc = kos.loads(data)
    drawing = doc.to_drawing()
    assert [e.entity_id for e in drawing.entities] == [405, 406, 407]
    assert drawing.normalized_closures == 1
    first, second, closing = drawing.entities
    assert first.source.approximation is second.source.approximation is None
    assert closing.geometry == kos.Line((0, 0), (10, 10))
    assert closing.source.segment_widths == ((0, 0),)
    (note,) = drawing.diagnostics
    assert (note.code, note.entity_id) == ("inferred-closing-edge", 407)
    assert closing.source.approximation == note.message
    assert doc.stp_bytes == data
    assert b"#403,#401" in doc.raw_entity(100)
    assert b"#103,#103" in doc.raw_entity(407)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"KOSDIC : 1.1", b"KOSDIC : 1.2"),
        (b".F.,#406", b".T.,#406"),
        (b"#102,#103", b"#1,#103"),
        (b"#103,#103", b"#102,#103"),
        (b"#403,#401", b"#403,#402"),
        (b"#202,#205,#208", b"#202,#205"),
        (b"curve style 1", b"other style 1"),
    ],
)
def test_closing_inference_requires_consistent_geometry_and_styling(old, new):
    data = reversed_composite()
    assert old in data
    drawing = kos.loads(data.replace(old, new)).to_drawing()
    assert "inferred-closing-edge" not in {d.code for d in drawing.diagnostics}
    assert kos.Line((0, 0), (10, 10)) not in [e.geometry for e in drawing.entities]


def test_do_not_infer_a_missing_taper():
    data = reversed_composite(((0, 0), (0, 0), (0, 1)))
    drawing = kos.loads(data).to_drawing()
    assert "inferred-closing-edge" not in {d.code for d in drawing.diagnostics}
    assert len(drawing.entities) == 4


@pytest.mark.parametrize("widths", [(0.0, 20.0), (20.0, 0.0)])
@pytest.mark.parametrize("scale,axes", [("1.,1.", (1, 1)), ("-2.,3.", (-2, 3))])
def test_taper_closes_at_the_intermediate_diameter(widths, scale, axes):
    # A radius-five quarter turn widens through its diameter at 45°.
    # Inside that point the inner face ends at the centre, with no fold.
    doc = edges([widths], arc=True, scale=scale)
    (arc,) = paths(doc, clip=False)
    inner = arc.get("d").split("L")[1].removesuffix("Z")
    points = [tuple(map(float, part.split()[-2:])) for part in inner.split("C")]
    if widths[0] > widths[1]:
        points.reverse()
    assert points[0] == pytest.approx([10 * axes[0], 10 * axes[1]])
    x, y = points[len(points) // 2]
    x, y = x / axes[0] - 10, y / axes[1] - 10
    angle = math.pi * (3 if widths[0] else 1) / 8
    assert (x, y) == pytest.approx((2.5 * math.cos(angle), 2.5 * math.sin(angle)))


def test_taper_wider_than_the_entire_arc_has_no_inner_turn():
    (arc,) = paths(edges([(10.0, 15.0)], arc=True), clip=False)
    assert arc.get("d").endswith("L10 10Z")


@pytest.fixture(scope="module")
def corpus_checker():
    script = Path(__file__).resolve().parents[1] / "scripts" / "check_corpus.py"
    return runpy.run_path(str(script))["check_svg"]


@pytest.mark.parametrize("arc", [True, False])
def test_corpus_distinguishes_pen_contours_from_viewport_masks(corpus_checker, arc):
    from test_svg import dashed

    widths = [(0.0, 6.0)] if arc else [(3.0, 1.0), (0.0, 4.0)]
    shape = cropped(edges(widths, scale="3.,2.", arc=arc), 39, 38)
    doc = dashed(shape.stp_bytes, 3.0, 1.0)
    root = ET.fromstring(doc.to_svg())
    assert len(root.findall(".//{*}clipPath")) == 1 + len(widths)
    assert not corpus_checker(doc, doc.to_paper().sheets[0])


@pytest.mark.parametrize(
    ("original", "replacement", "error"),
    [
        ('id="width0-0"', 'id="window0"', "Duplicate"),
        ('id="window0"', 'id="unrelated"', "Unexpected"),
        ('id="width0-0"', 'id="width0-99"', "Invalid SVG width"),
        ("url(#width0-0)", "url(#absent)", "Broken"),
        ("url(#width0-0)", "url(#window0)", "Misplaced"),
        ('clip-path="url(#window0)"', "", "Unused SVG viewport"),
        ('clip-path="url(#width0-0)"', "", "Unused SVG width"),
        ("url(#window0)", "url(#width0-0)", "Mismatched"),
    ],
)
def test_corpus_rejects_bad_clip_sources(
    monkeypatch, corpus_checker, original, replacement, error
):
    from test_svg import dashed

    doc = dashed(edges().stp_bytes)
    svg = doc.to_svg()
    assert original in svg
    monkeypatch.setattr(
        kos.Document, "to_svg", lambda self, **kw: svg.replace(original, replacement)
    )
    with pytest.raises(ValueError, match=error):
        corpus_checker(doc, doc.to_paper().sheets[0])


def test_corpus_rejects_missing_window_even_if_pen_mask_remains(
    monkeypatch, corpus_checker
):
    from test_svg import dashed

    doc = dashed(edges().stp_bytes)
    svg = doc.to_svg(clip=False)
    assert 'id="width0-0"' in svg
    monkeypatch.setattr(kos.Document, "to_svg", lambda self, **kw: svg)
    with pytest.raises(ValueError, match="Missing SVG viewport"):
        corpus_checker(doc, doc.to_paper().sheets[0])


@pytest.mark.parametrize("arc", [True, False])
def test_corpus_rejects_unmasked_dashed_taper(monkeypatch, corpus_checker, arc):
    from test_svg import dashed

    doc = dashed(edges([(2.0, 0.0)], scale="2.,3.", arc=arc).stp_bytes)
    svg = re.sub(r'<clipPath id="width0-0".*?</clipPath>', "", doc.to_svg())
    svg = svg.replace('clip-path="url(#width0-0)"', "")
    monkeypatch.setattr(kos.Document, "to_svg", lambda self, **kw: svg)
    with pytest.raises(ValueError, match="Missing SVG width"):
        corpus_checker(doc, doc.to_paper().sheets[0])
