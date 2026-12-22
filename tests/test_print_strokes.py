"""Affine DXF placements, camera masks and filled paper contours."""

from itertools import pairwise

import pytest
from test_widths import cropped, edges, read_dxf

import ezkosdic as kos


def projected_curve(doc, **options):
    curve = read_dxf(doc, **options)
    (ref,) = curve.doc.modelspace()
    assert ref.dxftype() == "INSERT" and ref.dxf.name.startswith("*U")
    assert curve.get_layout().name == ref.dxf.name
    assert curve.dxf.layer == ref.dxf.layer == "Edges"
    assert curve.dxf.color == 1
    return ref.matrix44(), curve.get_points("xyseb")


@pytest.mark.parametrize("scale", ["3.,2.", "-3.,2.", "2.,-3.", "-2.,-3."])
@pytest.mark.parametrize("turn", [False, True])
def test_wide_elliptical_arc_restores_taper_over_a_reflected_rotation(scale, turn):
    import math

    doc = edges([(1.0, 3.0)], scale=scale, arc=True)
    # Rotate the source axes before anisotropic placement. The resulting
    # ellipse axes are not orthogonal and the bulge has to be rephased.
    src = doc.stp_bytes.replace(
        b"#104=AXIS2_PLACEMENT_2D('',#103,#2);",
        b"#114=DIRECTION('',(4.,3.));#104=AXIS2_PLACEMENT_2D('',#103,#114);",
    )
    if turn:
        src = src.replace(b"PARAMETER_VALUE(0.)", b"PARAMETER_VALUE(0.75)").replace(
            b"1.5707963267948966)),.T.", b"7.033185307179586)),.F."
        )
    doc = kos.loads(src)
    ellipse = doc.to_drawing().entities[0].geometry
    matrix, vertices = projected_curve(doc, preserve_blocks=False)
    assert len(vertices) == 2
    sx, sy = map(float, scale.split(","))
    sign = 1 if sx * sy > 0 else -1
    for i, (x, y, start, end, bulge) in enumerate(vertices):
        theta = ellipse.start_param + ellipse.sweep * i / (2 if turn else 1)
        expected = [
            a + b * math.cos(theta) + c * math.sin(theta)
            for a, b, c in zip(ellipse.center, ellipse.axis_x, ellipse.axis_y)
        ]
        assert tuple(matrix.transform((x, y, 0)))[:2] == pytest.approx(expected)
        assert math.hypot(x, y) == pytest.approx(5)
        if turn:
            assert (start, end, bulge) == pytest.approx((1 + i, 2 + i, -sign))
        elif i == 0:
            assert (start, end, bulge) == pytest.approx(
                (1, 3, sign * math.tan(math.pi / 8))
            )
        else:
            assert (start, end, bulge) == (0, 0, 0)


def test_clipped_wide_ellipse_retains_the_taper_across_an_oblique_mask():
    import math

    from ezdxf.xclip import XClip

    doc = cropped(edges([(0.0, 4.0)], scale="3.,2.", arc=True), 39, 40)
    # A centreline clip can still report the exact interpolated pen.
    (part,) = doc.to_paper().entities
    start = math.acos(3 / 5)
    assert part.geometry.start_param == pytest.approx(start)
    assert part.source.segment_widths[0] == pytest.approx((8 * start / math.pi, 4))
    # Trimming at that angle would lose a wedge on the inside of the arc.
    # Put the complete curve in a scaled block behind the paper aperture.
    curve = read_dxf(doc, space="paper")
    (outer,) = curve.doc.modelspace()
    (ref,) = curve.doc.blocks[outer.dxf.name]
    assert ref.dxftype() == "INSERT" and ref.dxf.name == curve.get_layout().name
    assert not XClip(ref).has_clipping_path
    clip = XClip(outer)
    assert clip.is_clipping_enabled
    assert [tuple(p) for p in clip.get_wcs_clipping_path().vertices] == [
        (0, 0),
        (39, 0),
        (39, 40),
        (0, 40),
    ]
    matrix = ref.matrix44()
    first, last = curve.get_points("xyseb")
    assert tuple(matrix.transform((*first[:2], 0)))[:2] == pytest.approx((45, 20))
    assert tuple(matrix.transform((*last[:2], 0)))[:2] == pytest.approx((30, 30))
    assert first[2:] == pytest.approx((0, 4, math.tan(math.pi / 8)))


def test_oblique_polyline_faces_are_restored_across_the_original_normal():
    import math

    doc = edges([(1.0, 2.0)], scale="3.,2.")
    doc = kos.loads(doc.stp_bytes.replace(b"(#1,#102)", b"(#1,#103)"))
    matrix, vertices = projected_curve(doc, preserve_blocks=False)
    p, q = vertices
    assert p[2:] == (1, 2, 0)
    length = math.dist(p[:2], q[:2])
    nx, ny = (p[1] - q[1]) / length, (q[0] - p[0]) / length
    outer = matrix.transform((q[0] + nx, q[1] + ny, 0))
    assert tuple(outer)[:2] == pytest.approx(
        (30 - 3 / math.sqrt(2), 20 + 2 / math.sqrt(2))
    )


def test_source_ellipse_and_inconsistent_width_placement_are_not_faked():
    doc = edges([(1.0, 0.0)], scale="3.,2.", arc=True)
    ell = kos.loads(
        doc.stp_bytes.replace(b"CIRCLE('',#104,5.)", b"ELLIPSE('',#104,5.,4.)")
    )
    result = ell.to_ir(preserve_blocks=False, validate=False)
    (row,) = result.document["entities"]
    assert row["kind"] == "ELLIPSE" and "metadata" not in row
    assert "source metadata only" in result.diagnostics[-1].message

    pytest.importorskip("cad2d_ir")
    result = doc.to_ir(preserve_blocks=False)
    result.document["entities"][0]["metadata"]["kosdic"]["width_insert"]["yscale"] = 3.0
    with pytest.raises(ValueError, match="elliptical polyline placement"):
        result.to_dxf()


def shifted_stroke(y, widths=(4.0, 4.0)):
    doc = edges([widths])
    return kos.loads(
        doc.stp_bytes.replace(
            b"#100=POLYLINE('',(#1,#102))",
            f"""#111=CARTESIAN_POINT('',(10.,{y}.));
#112=CARTESIAN_POINT('',(0.,{y}.));
#100=POLYLINE('',(#112,#111))""".encode(),
        )
    )


@pytest.mark.parametrize(
    ("y", "visible", "partial"),
    [
        (-3, False, False),
        (-2, False, False),
        (-1, True, True),
        (0, True, True),
        (1, True, True),
        (2, True, False),
    ],
)
def test_full_pen_visibility_is_distinct_from_centreline_visibility(
    y, visible, partial
):
    from test_layouts import reopen

    doc = shifted_stroke(y)
    paper = doc.to_paper(stroke_mode="mask")
    assert bool(paper.entities) == visible
    assert paper.clipped_count == int(partial or not visible)
    assert paper.outside_count == int(not visible)
    assert (
        not doc.to_paper(clip=False, stroke_mode="mask").entities[0].source.stroke_clip
    )
    assert not doc.to_drawing().entities[0].source.stroke_clip
    assert bool(doc.to_paper().entities) == (y >= 0)
    ir = doc.to_ir(space="paper")
    dx = reopen(ir.to_dxf())
    assert bool(len(dx.modelspace())) == visible
    if visible:
        (item,) = paper.entities
        assert bool(item.source.stroke_clip) == partial
        (row,) = ir.document["entities"]
        assert bool(row["source"]["metadata"].get("stroke_clip")) == partial
        (entity,) = dx.modelspace()
        assert entity.dxftype() == ("INSERT" if partial else "LWPOLYLINE")


def test_spatial_filter_recovers_a_visible_strip_with_an_invisible_centreline():
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.recorder import Recorder
    from test_layouts import reopen

    doc = shifted_stroke(-1, widths=(0.0, 4.0))
    dx = reopen(doc.to_dxf(space="paper"))
    backend = Recorder()
    Frontend(RenderContext(dx), backend).draw_layout(dx.modelspace())
    bounds = backend.player().bbox()
    assert tuple(bounds.extmin)[:2] == pytest.approx((5, 0))
    assert tuple(bounds.extmax)[:2] == pytest.approx((10, 1))


@pytest.mark.parametrize("pair", [(4.0, 4.0), (4.0, 0.0), (0.0, 4.0)])
def test_only_the_outer_side_of_an_arc_reaches_the_window(pair):
    from ezdxf.xclip import XClip

    doc = cropped(edges([pair], arc=True), 16 if pair[0] else 20, 20 if pair[0] else 16)
    assert not doc.to_paper().clipped_count
    paper = doc.to_paper(stroke_mode="mask")
    (item,) = paper.entities
    assert paper.clipped_count == 1 and item.source.stroke_clip == (
        paper.views[0].window,
    )
    curve = read_dxf(doc, space="paper")
    (outer,) = curve.doc.modelspace()
    assert XClip(outer).is_clipping_enabled
    assert curve.get_points("se")[0] == pair
    assert not read_dxf(doc, space="paper", clip=False).doc.query("INSERT")


def test_wide_stroke_across_a_hole_shares_one_editable_polyline():
    from ezdxf.xclip import XClip
    from test_text_clip import HOLE, area

    doc = shifted_stroke(5, widths=(8.0, 8.0))
    doc = kos.loads(
        doc.stp_bytes.replace(b"#4,.T.,#5)", b"#4,.T.,#50)").replace(
            b"#100=POLYLINE", HOLE.encode() + b"#100=POLYLINE"
        )
    )
    assert len(doc.to_paper().entities) == 2
    (item,) = doc.to_paper(stroke_mode="mask").entities
    assert sum(area(r) for r in item.source.stroke_clip) == pytest.approx(84.0)
    curve = read_dxf(doc, space="paper")
    refs = list(curve.doc.modelspace())
    assert len(refs) == 2 and {r.dxf.name for r in refs} == {curve.get_layout().name}
    assert all(XClip(ref).is_clipping_enabled for ref in refs)


def test_printing_a_clipped_elliptical_taper_keeps_the_pen_and_the_aperture():
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.recorder import Recorder
    from test_layouts import reopen

    doc = cropped(edges([(0.0, 4.0)], scale="3.,2.", arc=True), 39, 40)
    counts = []
    for tolerance in (0.1, 0.001):
        ir = doc.to_ir(space="paper", stroke_mode="outline", clip_tolerance=tolerance)
        (row,) = ir.document["entities"]
        assert row["kind"] == "HATCH" and row["solid"]
        assert row["source"]["metadata"]["segment_widths"] == [[0, 4]]
        assert ir.statistics.approximated == 1
        counts.append(len(row["loops"][0]["vertices"]))
        dx = reopen(ir.to_dxf())
        assert not dx.query("INSERT")
        recorder = Recorder()
        Frontend(RenderContext(dx), recorder).draw_layout(dx.modelspace())
        box = recorder.player().bbox()
        assert tuple(box.extmax)[:2] == pytest.approx((39, 34), abs=tolerance)
        assert box.extmin.x == pytest.approx(30, abs=tolerance)
        assert box.extmin.y < 26.0
    assert counts[1] > counts[0]


def test_printed_taper_remains_between_oblique_end_faces():
    import math

    doc = edges([(1.0, 2.0)], scale="3.,2.")
    doc = kos.loads(doc.stp_bytes.replace(b"(#1,#102)", b"(#1,#103)"))
    ir = doc.to_ir(space="paper", stroke_mode="outline", clip=False)
    (row,) = ir.document["entities"]
    assert row["kind"] == "HATCH"
    x, y = 3 / math.sqrt(2), 2 / math.sqrt(2)
    actual = row["loops"][0]["vertices"]
    for p, q in zip(
        actual,
        [(-x / 2, y / 2), (30 - x, 20 + y), (30 + x, 20 - y), (x / 2, -y / 2)],
        strict=True,
    ):
        assert p == pytest.approx(q)


@pytest.mark.parametrize(("width", "holes"), [(2.0, 1), (10.0, 0), (13.0, 0)])
def test_whole_pen_turn_is_a_disk_or_annulus(width, holes):
    from test_layouts import reopen

    doc = edges([(width, width)], arc=True)
    doc = kos.loads(doc.stp_bytes.replace(b"1.5707963267948966", b"6.283185307179586"))
    ir = doc.to_ir(space="paper", stroke_mode="outline", clip=False)
    (row,) = ir.document["entities"]
    assert row["kind"] == "HATCH" and row["solid"]
    assert [p["is_outer"] for p in row["loops"]] == [True] + [False] * holes
    assert all(len(p) == 3 for loop in row["loops"] for p in loop["vertices"])
    assert len(reopen(ir.to_dxf()).modelspace()[0].paths) == 1 + holes


def test_full_taper_splits_at_the_opposite_radius_for_printing():
    doc = edges([(1.0, 3.0)], arc=True)
    doc = kos.loads(doc.stp_bytes.replace(b"1.5707963267948966", b"6.283185307179586"))
    paper = doc.to_paper(stroke_mode="outline")
    assert [e.source.segment_widths for e in paper.entities] == [((1, 2),), ((2, 3),)]
    assert all(e.geometry.solid and e.geometry.closed for e in paper.entities)
    ir = doc.to_ir(space="paper", stroke_mode="outline")
    assert ir.statistics.approximated == 2 and not ir.statistics.skipped


def test_printed_strokes_preserve_zero_width_neighbours_and_masked_centrelines():
    doc = edges()
    paper = doc.to_paper(stroke_mode="outline")
    assert [e.kind for e in paper.entities] == ["fill", "line"]
    assert paper.entities[1].style.line_width == 0.0
    assert not doc.to_paper().entities[0].source.stroke_clip
    wide = shifted_stroke(-1)
    assert not wide.to_ir(space="paper", stroke_mode="centerline").document["entities"]
    (row,) = wide.to_ir(space="paper", stroke_mode="outline").document["entities"]
    assert row["kind"] == "HATCH" and row["source"]["metadata"]["segment_widths"] == [
        [4.0, 4.0]
    ]


def test_solid_printed_dashes_do_not_restart_at_the_edge():
    from test_svg import dashed

    doc = dashed(shifted_stroke(5, (2.0, 4.0)).stp_bytes, 2.0, 1.0)
    full = doc.to_paper(stroke_mode="outline")
    cropped_paper = cropped(doc, 6, 12).to_paper(stroke_mode="outline")
    assert len(full.entities) == 4 and len(cropped_paper.entities) == 3
    for item in full.entities:
        assert item.geometry.solid and not item.style.dashes
    assert cropped_paper.entities[:2] == full.entities[:2]
    assert full.entities[0].source.segment_widths[0] == pytest.approx((2.0, 2.3))
    assert full.entities[-1].source.segment_widths[0] == pytest.approx((3.7, 4.0))
    pts = cropped_paper.entities[-1].geometry.loops[0][0].geometry.points
    assert sorted({round(p[0], 5) for p in pts}) == [5.5, 6.0]


def test_dots_on_a_short_closed_polygon_and_a_round_camera_edge():
    from test_layouts import reopen
    from test_svg import dashed

    doc = edges([(2.0, 2.0)] * 3)
    source = doc.stp_bytes.replace(b"(#1,#102,#103)", b"(#1,#102,#103,#1)")
    doc = dashed(source, 1e-10, 20.0)
    p = doc.to_paper(stroke_mode="outline", clip=False)
    circles = [e.geometry.loops[0][0].geometry for e in p.entities]
    assert [(c.center, c.radius) for c in circles] == [
        ((0, 0), 1),
        ((10, 0), 1),
        ((10, 10), 1),
    ]
    dx = reopen(doc.to_dxf(space="paper", stroke_mode="outline"))
    assert [e.dxftype() for e in dx.modelspace()] == ["HATCH"] * 3


def test_dashed_stroke_budget_preserves_the_editable_curve_with_diagnostic():
    from test_svg import dashed

    doc = dashed(shifted_stroke(5).stp_bytes, 1e-12, 1e-11)
    paper = doc.to_paper(stroke_mode="outline")
    assert paper.entities[0].kind == "line"
    assert paper.entities[0].style.dashes == (1e-12, -1e-11)
    assert [d.code for d in paper.diagnostics] == ["dashed-stroke"]


def test_stroke_choice_is_an_explicit_paper_operation(tmp_path):
    import json

    import ezdxf

    from ezkosdic.__main__ import main

    doc = shifted_stroke(-1)
    with pytest.raises(ValueError, match="paper space"):
        doc.to_ir(space="model", stroke_mode="outline")
    with pytest.raises(ValueError, match="stroke_mode"):
        doc.to_paper(stroke_mode="invalid")
    f = tmp_path / "wide.stp"
    f.write_bytes(doc.stp_bytes)
    for command in ("drawing", "ir", "dxf"):
        output = tmp_path / f"wide.{command}"
        assert (
            main(
                [
                    command,
                    str(f),
                    "--space",
                    "paper",
                    "--stroke-mode",
                    "outline",
                    "-o",
                    str(output),
                ]
            )
            == 0
        )
        if command == "dxf":
            assert [e.dxftype() for e in ezdxf.readfile(output).modelspace()] == [
                "HATCH"
            ]
        elif command == "drawing":
            assert (
                json.loads(output.read_text())["entities"][0]["geometry"]["kind"]
                == "fill"
            )
        else:
            assert json.loads(output.read_text())["entities"][0]["kind"] == "HATCH"


@pytest.mark.parametrize("scale", ["2.,3.", "-2.,3."])
def test_thick_dashes_are_not_dots_after_projection(scale):
    from test_svg import dashed
    from test_widths import paths

    doc = dashed(edges([(0.0, 20.0)], scale=scale, arc=True).stp_bytes, 2.0, 1.0)
    (arc,) = paths(doc, clip=False)
    assert float(arc.get("stroke-width")) > 40
    assert arc.get("stroke-dasharray") == "2 1"
    assert arc.get("stroke-linecap") is None
    paper = doc.to_paper(clip=False, stroke_mode="outline")
    # Preserve the width change within every dash and the phase at the ends.
    widths = [e.source.segment_widths[0] for e in paper.entities]
    assert len(widths) == 7
    assert widths[0][0] == 0 and widths[-1][1] == 20
    assert all(a < b for a, b in widths)
    assert all(a[1] < b[0] for a, b in pairwise(widths))
