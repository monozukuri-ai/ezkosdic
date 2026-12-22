"""Editable, per-occurrence DXF masks on flattened labels."""

import math

import pytest
from ezdxf.xclip import XClip
from kosdic_data import DIMENSION, FILL, LEADER, TEXT, lettering, scene
from test_layouts import cameras, reopen
from test_paper import DISK, NOTCH, VIEWS, mask

import ezkosdic as kos


def label(x=5, y=5):
    return lettering("ABCD", height=3.0, width=3.0, extent=10.0).replace(
        "15.,14.", f"{x}.,{y}."
    )


def assert_mask(dx, ref, vertices):
    assert ref.dxftype() == "INSERT"
    clip = XClip(ref)
    assert clip.is_clipping_enabled and not clip.is_inverted_clip
    assert clip.get_xclip_frame_policy() == 0
    path = clip.get_wcs_clipping_path().vertices
    assert len(path) == len(vertices)
    for point, expected in zip(path, vertices):
        assert tuple(point) == pytest.approx(expected)
    (text,) = dx.blocks[ref.dxf.name]
    assert text.dxftype() == "TEXT"
    assert ref.dxf.layer == text.dxf.layer
    return text


def test_partial_text_masks_in_paper_only():
    doc = kos.loads(scene(TEXT).replace(b"120.,80.", b"3.,5."))
    paper = doc.to_paper()
    (item,) = paper.entities
    (vertices,) = item.source.text_clip
    assert vertices == ((0, 0), (3, 0), (3, 5), (0, 5))
    ir = doc.to_ir(space="paper")
    (row,) = ir.document["entities"]
    assert row["kind"] == "TEXT" and row["text"] == item.geometry.text
    assert row["source"]["metadata"]["text_clip"] == [[list(p) for p in vertices]]
    dx = reopen(ir.to_dxf())
    (ref,) = dx.modelspace()
    text = assert_mask(dx, ref, vertices)
    assert text.dxf.text == item.geometry.text
    assert text.dxf.rotation == pytest.approx(90)
    assert not doc.to_drawing().entities[0].source.text_clip
    assert not doc.to_paper(clip=False).entities[0].source.text_clip
    flat = reopen(doc.to_dxf(space="paper", clip=False))
    assert [e.dxftype() for e in flat.modelspace()] == ["TEXT"]
    # The native layout has a real viewport. Do not cut the shared model.
    original = reopen(doc.to_dxf(space="layout"))
    assert len(cameras(original.layout())) == 1
    assert all(not XClip(e).has_clipping_path for e in original.query("INSERT"))


def test_repeated_label_gets_a_distinct_transformed_window_for_each_image():
    data = scene(label(120, 36) + VIEWS, extra_sheet=",#58,#59").replace(
        b"12.,8.,#3", b"24.,8.,#3"
    )
    doc = kos.loads(data)
    paper = doc.to_paper()
    assert len(paper.entities) == 3
    dx = reopen(doc.to_dxf(space="paper"))
    refs = list(dx.modelspace())
    assert len(refs) == 3 and len({e.dxf.name for e in refs}) == 3
    for ref, view, item in zip(refs, paper.views, paper.entities):
        assert item.source.text_clip == (view.window,)
        assert assert_mask(dx, ref, view.window).dxf.text == "ABCD"

    # The two nonuniform images fall back to paper geometry on the tab.
    layout = reopen(doc.to_dxf(space="layout"))
    assert len(cameras(layout.layout())) == 1
    assert all(not XClip(e).has_clipping_path for e in layout.modelspace())
    inserts = list(layout.layout().query("INSERT"))
    assert len(inserts) == 2
    for ref, view in zip(inserts, paper.views[1:]):
        assert_mask(layout, ref, view.window)


def test_shaped_aperture_and_disjoint_text_clips_reuse_the_editable_label():
    doc = mask(label())
    (ring,) = doc.to_paper().entities[0].source.text_clip
    assert len(ring) == 8
    for corner in [(3, 3), (7, 3)]:
        assert min(math.dist(p, corner) for p in ring) < 1e-8
    dx = reopen(doc.to_dxf(space="paper"))
    assert_mask(dx, dx.modelspace()[0], ring)

    data = (
        scene(
            label()
            + NOTCH
            + """
#64=CARTESIAN_POINT('',(0.,4.));
#65=AXIS2_PLACEMENT_2D('',#64,#2);
#66=PLANAR_BOX('',10.,5.,#65);
"""
        )
        .replace(b"#4,.T.,#5)", b"#66,.T.,#50)")
        .replace(b"#12,#4", b"#12,#66")
    )
    doc = kos.loads(data)
    a, b = doc.to_paper().entities[0].source.text_clip
    dx = reopen(doc.to_dxf(space="paper"))
    first, second = dx.modelspace()
    assert assert_mask(dx, first, a) is assert_mask(dx, second, b)
    assert sorted(({round(p[0], 7) for p in ring} for ring in (a, b)), key=min) == [
        {0, 3},
        {7, 10},
    ]


def test_round_text_clip_uses_paper_tolerance():
    doc = mask(label(), DISK)
    lengths = []
    for tolerance in (0.1, 0.001):
        out = doc.to_paper(clip_tolerance=tolerance)
        (ring,) = out.entities[0].source.text_clip
        dx = reopen(doc.to_dxf(space="paper", clip_tolerance=tolerance))
        assert_mask(dx, dx.modelspace()[0], ring)
        lengths.append(len(ring))
        for p, q in zip(ring, (*ring[1:], ring[0])):
            mid = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
            assert abs(math.dist(mid, (5, 5)) - 4) <= tolerance
    assert lengths[1] > lengths[0]


def test_native_dimension_text_is_clipped_in_its_graphics_block():
    doc = kos.loads(scene(DIMENSION).replace(b"120.,80.", b"120.,26."))
    dx = reopen(doc.to_dxf(space="paper", native_annotations=True))
    (dimension,) = dx.modelspace()
    assert dimension.get_measurement() == pytest.approx(60)
    (ref,) = dimension.get_geometry_block().query("INSERT")
    (ring,) = next(doc.to_paper().of_kind("text")).source.text_clip
    assert assert_mask(dx, ref, ring).dxf.text == dimension.dxf.text == "60 REF"


def test_xclip_is_evaluated_by_the_dxf_drawing_frontend():
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.recorder import Recorder

    doc = kos.loads(scene(label()).replace(b"120.,80.", b"5.,10."))
    for enabled in (False, True):
        dx = reopen(doc.to_dxf(space="paper", clip=enabled))
        backend = Recorder()
        Frontend(RenderContext(dx), backend).draw_layout(dx.modelspace())
        bounds = backend.player().bbox()
        assert bounds.has_data
        if enabled:
            assert bounds.extmin.x >= -1e-8 and bounds.extmax.x <= 5.0 + 1e-8
        else:
            assert bounds.extmax.x > 5.0


def test_bad_text_clip_metadata_is_rejected():
    doc = kos.loads(scene(label()).replace(b"120.,80.", b"5.,10."))
    ir = doc.to_ir(space="paper")
    ir.document["entities"][0]["source"]["metadata"]["text_clip"] = [[[0, 0], [1, 0]]]
    with pytest.raises(ValueError, match="text clipping polygon"):
        ir.to_dxf()


# Retrace a diagonal from the outer square to the central, excluded square.
HOLE = """
#50=POLYLINE('',(#1,#51,#52,#57,#1,#55,#54,#53,#56,#55,#1));
#51=CARTESIAN_POINT('',(10.,0.));
#52=CARTESIAN_POINT('',(10.,10.));
#53=CARTESIAN_POINT('',(7.,7.));
#54=CARTESIAN_POINT('',(7.,3.));
#55=CARTESIAN_POINT('',(3.,3.));
#56=CARTESIAN_POINT('',(3.,7.));
#57=CARTESIAN_POINT('',(0.,10.));
"""


def area(points):
    return (
        abs(
            sum(
                p[0] * q[1] - p[1] * q[0]
                for p, q in zip(points, (*points[1:], points[0]))
            )
        )
        / 2
    )


def test_hidden_interior_of_a_label_with_a_fully_visible_perimeter():
    body = lettering("ABCDE", height=7.0, width=2.0, extent=8.0).replace(
        "15.,14.", "5.,5."
    )
    doc = mask(body, HOLE)
    paper = doc.to_paper()
    assert paper.clipped_count == 1
    rings = paper.entities[0].source.text_clip
    assert len(rings) == 2
    assert sum(map(area, rings)) == pytest.approx(100 - 16)
    dx = reopen(doc.to_dxf(space="paper"))
    refs = list(dx.modelspace())
    assert len(refs) == 2
    assert assert_mask(dx, refs[0], rings[0]) is assert_mask(dx, refs[1], rings[1])


def test_hidden_interior_of_an_otherwise_uncut_solid_fill():
    solid = (
        FILL.replace("(#102,#103)", "(#102)")
        .replace("#1,#111,#112,#113,#1", "#109,#111,#112,#113,#109")
        .replace("(4.,0.)", "(8.,2.)")
        .replace("(4.,4.)", "(8.,8.)")
        .replace("(0.,4.)", "(2.,8.)")
    )
    doc = mask(solid, HOLE)
    assert len(doc.to_paper(clip=False).entities[0].geometry.loops) == 1
    paper = doc.to_paper()
    assert paper.clipped_count == 1
    (fill,) = paper.of_kind("fill")
    assert len(fill.geometry.loops) == 2
    dx = reopen(doc.to_dxf(space="paper"))
    (hatch,) = dx.query("HATCH")
    assert sorted(area(p.vertices) for p in hatch.paths) == pytest.approx([16, 36])


def test_an_intact_round_terminator_does_not_blank_through_a_hole():
    pinhole = HOLE.replace("10.", "24.").replace("3.", "14.8").replace("7.", "15.2")
    doc = mask(LEADER.replace("open arrow", "blanked dot"), pinhole)
    dx = reopen(doc.to_dxf(space="paper"))
    assert [e.dxftype() for e in dx.modelspace()] == [
        "LWPOLYLINE",
        "WIPEOUT",
        "WIPEOUT",
        "CIRCLE",
    ]
    (dot,) = dx.query("CIRCLE")
    covered = sum(area(m.boundary_path_wcs()) for m in dx.query("WIPEOUT"))
    assert covered == pytest.approx(math.pi * dot.dxf.radius**2 - 0.4**2, abs=0.001)


def test_unrepresentable_filter_does_not_reject_an_analytic_label():
    doc = mask(label(), DISK)
    paper = doc.to_paper(clip_tolerance=1e-14)
    assert not paper.entities[0].source.text_clip
    assert any(
        d.code == "partial-text-clip" and "No simple spatial filter" in d.message
        for d in paper.diagnostics
    )
    dx = reopen(doc.to_dxf(space="paper", clip_tolerance=1e-14))
    assert [e.dxftype() for e in dx.modelspace()] == ["TEXT"]
