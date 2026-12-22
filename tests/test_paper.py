import math

import pytest
from kosdic_data import ARC, FILL, LINE, TEXT, exchange, scene

import ezkosdic as kos

# A concave viewport with a notch across y=5.
NOTCH = """
#50=POLYLINE('',(#1,#51,#52,#53,#54,#55,#56,#57,#1));
#51=CARTESIAN_POINT('',(10.,0.));
#52=CARTESIAN_POINT('',(10.,10.));
#53=CARTESIAN_POINT('',(7.,10.));
#54=CARTESIAN_POINT('',(7.,3.));
#55=CARTESIAN_POINT('',(3.,3.));
#56=CARTESIAN_POINT('',(3.,10.));
#57=CARTESIAN_POINT('',(0.,10.));
"""

CROSS = """
#100=POLYLINE('',(#102,#103));
#101=STYLED_ITEM('Edges',(#35),#100);
#102=CARTESIAN_POINT('',(-2.,5.));
#103=CARTESIAN_POINT('',(12.,5.));
"""

DISK = """
#50=CIRCLE('',#52,4.);
#51=CARTESIAN_POINT('',(5.,5.));
#52=AXIS2_PLACEMENT_2D('',#51,#2);
"""

VIEWS = """
#50=CARTESIAN_POINT('',(30.,10.));
#51=AXIS2_PLACEMENT_2D('',#50,#2);
#52=DIRECTION('',(0.,1.));
#53=AXIS2_PLACEMENT_2D('',#50,#52);
#54=PLANAR_BOX('',12.,8.,#3);
#55=CAMERA_IMAGE_2D_WITH_SCALE('',#12,#54);
#56=PRESENTATION_VIEW('Detail',(#55),#9);
#57=CAMERA_USAGE(#3,#56);
#58=MAPPED_ITEM('',#57,#53);
#59=MAPPED_ITEM('',#57,#51);
#60=POLYLINE('',(#1,#50));
#61=STYLED_ITEM('Title',(#35),#60);
#62=DRAWING_SHEET_REVISION_USAGE(#15,#63,'A-1');
#63=DRAUGHTING_DRAWING_REVISION('',#64,'');
#64=DRAWING_DEFINITION('','');
"""


def mask(entity, shape=NOTCH, window=True, **kw):
    data = scene(entity + shape, **kw).replace(
        b"#4,.T.,#5)", b"#4," + (b".T." if window else b".F.") + b",#50)"
    )
    return kos.loads(data)


def multi():
    return kos.loads(scene(LINE + VIEWS, extra_sheet=",#58,#59,#61"))


def test_paper_image_rotation_scale_and_repeated_placement():
    d = multi()
    dr = d.to_paper()
    assert not dr.diagnostics
    assert dr.space == "paper" and dr.sheets[0].number == "A-1"
    assert dr.sheets[0].unit == "mm"
    assert [v.mapping_id for v in dr.views] == [14, 58, 59]
    assert [e.source.view_index for e in dr.entities] == [0, 1, 2, None]
    assert dr.views[1].window == (
        (30.0, 10.0),
        (30.0, 22.0),
        (22.0, 22.0),
        (22.0, 10.0),
    )
    assert dr.views[1].model_to_paper == pytest.approx(
        (0.0, 0.1, -0.1, 0.0, 30.0, 10.0)
    )
    assert [e.geometry.end for e in dr.entities] == [
        (3.0, 4.0),
        (29.6, 10.3),
        (30.3, 10.4),
        (30.0, 10.0),
    ]
    assert dr.placements[1].transform == dr.views[1].model_to_paper
    assert all(e.geometry.end == (3.0, 4.0) for e in d.to_drawing(view_id=56).entities)
    assert d.to_paper(view_id=56).entities[1].geometry == dr.entities[2].geometry


def test_sheet_origin_view_origin_image_offset_and_window_frame():
    extra = (
        VIEWS
        + """
#65=CARTESIAN_POINT('',(1.,2.));
#66=AXIS2_PLACEMENT_2D('',#65,#2);
#67=PLANAR_BOX('',6.,4.,#66);
#68=PLANAR_BOX('',12.,8.,#51);
#69=PLANAR_BOX('',80.,60.,#66);
#70=AXIS2_PLACEMENT_2D('',#1,#52);
#71=PLANAR_BOX('',6.,4.,#70);
"""
    )
    data = (
        scene(LINE + extra, extra_sheet=",#61")
        .replace(b"#4,.T.,#5", b"#67,.T.,#5")
        .replace(b"#12,#4", b"#12,#68")
        .replace(b"#3,#10", b"#51,#10")
        .replace(b"#13,#3", b"#13,#53")
        .replace(b"#15,#4", b"#15,#69")
    )
    dr = kos.loads(data).to_paper()
    assert dr.views[0].model_to_paper == pytest.approx((0.0, 2.0, -2.0, 0.0, 33.0, 6.0))
    assert dr.views[0].window == ((29.0, 8.0), (29.0, 20.0), (21.0, 20.0), (21.0, 8.0))
    assert dr.entities[0].geometry == kos.Line((29.0, 9.0), (25.0, 12.0))
    assert dr.entities[1].geometry == kos.Line((-1.0, -2.0), (29.0, 8.0))
    assert dr.clipped_count == 1 and dr.outside_count == 0
    assert kos.loads(data).to_paper(clip=False).entities[0].geometry.start == (
        33.0,
        6.0,
    )
    angled = kos.loads(data.replace(b"#67,.T.", b"#71,.T.")).to_paper(clip=False)
    assert angled.views[0].model_to_paper == pytest.approx(
        (2.0, 0.0, 0.0, 2.0, 29.0, 8.0)
    )


def test_shared_box_origin_is_used_once():
    data = (
        scene(
            CROSS
            + """
    #50=CARTESIAN_POINT('',(-2.,3.));
    #51=AXIS2_PLACEMENT_2D('',#50,#2);
    #52=DIRECTION('',(0.,0.));
    #53=AXIS2_PLACEMENT_2D('',#1,#52);
    """,
            origin="#3",
        )
        .replace(b"120.,80.,#3", b"14.,10.,#51")
        .replace(b"#3,#10", b"#53,#10")
        .replace(b"#13,#3", b"#13,#51")
    )
    dr = kos.loads(data).to_paper()
    assert dr.views[0].shared_frame and not dr.diagnostics
    assert dr.entities[0].geometry == kos.Line((0.0, 2.0), (14.0, 2.0))
    invalid = kos.loads(data.replace(b"14.,10.,", b"14.,0.,")).to_paper()
    assert invalid.entities == dr.entities
    assert invalid.diagnostics[0].code == "degenerate-paper-size"
    bad = kos.loads(data.replace(b"#13,#51", b"#13,#3")).to_paper()
    assert not bad.entities and bad.skipped_count == 1
    assert bad.diagnostics[0].code == "unknown-paper-transform"


def test_concave_shape_splits_lines_without_splitting_model_data():
    doc = mask(CROSS)
    dr = doc.to_paper()
    assert not dr.diagnostics and dr.views[0].clip_id == 50
    assert dr.views[0].boundary[0].geometry.closed
    assert [e.geometry for e in dr.entities] == [
        kos.Line((0.0, 5.0), (3.0, 5.0)),
        kos.Line((7.0, 5.0), (10.0, 5.0)),
    ]
    assert dr.entities[0].source == dr.entities[1].source
    assert dr.clipped_count == 1 and not dr.outside_count
    assert len(doc.to_paper(clip=False).entities) == len(doc.to_drawing().entities) == 1
    assert doc.to_drawing().entities[0].geometry.start == (-2.0, 5.0)


def test_window_and_shape_are_independent_and_closed_edges_count():
    assert mask(CROSS, window=False).to_paper().entities[1].geometry.end == (10.0, 5.0)
    limited = kos.loads(
        scene(CROSS + DISK)
        .replace(b"120.,80.", b"6.,10.")
        .replace(b".T.,#5)", b".T.,#50)")
    ).to_paper()
    assert limited.entities[0].geometry == kos.Line((1.0, 5.0), (6.0, 5.0))
    edge = kos.loads(scene(CROSS.replace(".,5.", ".,0."))).to_paper()
    assert edge.entities[0].geometry == kos.Line((0.0, 0.0), (12.0, 0.0))
    off = kos.loads(scene(CROSS).replace(b".T.,#5)", b".F.,#5)")).to_paper()
    assert off.entities[0].geometry.start == (-2.0, 5.0)
    outside = mask(CROSS.replace(".,5.", ".,11.")).to_paper()
    assert outside.outside_count == 1 and not outside.entities
    invalid = mask(CROSS, "#50=POLYLINE('',(#1,#102,#103));").to_paper()
    assert (
        not invalid.views[0].clip_valid
        and invalid.diagnostics[0].code == "invalid-clip"
    )
    assert invalid.entities[0].geometry.start == (0.0, 5.0)


@pytest.mark.parametrize("sweep", [True, False])
def test_signed_arcs_survive_the_cut(sweep):
    body = ARC
    if not sweep:
        body = (
            ARC.replace("4.71238898038469", "START")
            .replace("1.5707963267948966", "4.71238898038469")
            .replace("START", "1.5707963267948966")
            .replace(".T.,.PARAMETER.", ".F.,.PARAMETER.")
        )
    dr = kos.loads(scene(body)).to_paper()
    (a,) = dr.entities
    assert isinstance(a.geometry, kos.Arc)
    assert a.geometry.start_angle % math.tau == pytest.approx(
        0.0 if sweep else math.pi / 2
    )
    assert a.geometry.sweep == pytest.approx(math.pi / 2 if sweep else -math.pi / 2)


def test_circle_seam_ellipse_and_circular_mask():
    data = scene("#100=CIRCLE('',#3,2.);#101=STYLED_ITEM('',(#35),#100);")
    arc = kos.loads(data).to_paper().entities[0].geometry
    assert isinstance(arc, kos.Arc) and arc.sweep == pytest.approx(math.pi / 2)
    ell = (
        kos.loads(data.replace(b"#3,1.,1.", b"#3,3.,2."))
        .to_paper()
        .entities[0]
        .geometry
    )
    assert ell.axis_x == (6.0, 0.0) and ell.axis_y == (0.0, 4.0)
    assert ell.sweep == pytest.approx(math.pi / 2)
    # Equal radii at distance four yield a 120-degree arc across the parameter seam.
    circle = """
    #100=CIRCLE('',#103,4.);
    #101=STYLED_ITEM('',(#35),#100);
    #102=CARTESIAN_POINT('',(1.,5.));
    #103=AXIS2_PLACEMENT_2D('',#102,#2);
    """
    dr = mask(circle, DISK, window=False).to_paper()
    (a,) = dr.entities
    assert a.geometry.start_angle == pytest.approx(5 * math.pi / 3)
    assert a.geometry.sweep == pytest.approx(2 * math.pi / 3)
    coincident = mask(circle.replace("(1.,5.)", "(5.,5.)"), DISK).to_paper()
    assert isinstance(coincident.entities[0].geometry, kos.Circle)
    tangent = mask(CROSS.replace(".,5.", ".,9."), DISK).to_paper()
    assert not tangent.entities


def test_bezier_subdivision_preserves_control_points():
    body = (
        CROSS.replace(
            "#100=POLYLINE('',(#102,#103));",
            "#100=BEZIER_CURVE('',2,(#102,#104,#103),.UNSPECIFIED.,.F.,.F.);",
        )
        + """
    #104=CARTESIAN_POINT('',(5.,12.));
    """
    )
    dr = kos.loads(scene(body)).to_paper()
    curve = dr.entities[0].geometry
    assert isinstance(curve, kos.Bezier)
    assert curve.control_points[0] == pytest.approx((0.0, 5.0 + 12.0 / 7.0))
    assert curve.control_points[1] == pytest.approx((6.0, 11.0))
    assert curve.control_points[2] == (12.0, 5.0)
    assert not dr.diagnostics


def test_hole_survives_clipping_and_intersected_circle_remains_arcs():
    dr = kos.loads(scene(FILL).replace(b"120.,80.", b"3.5,5.")).to_paper()
    shape = dr.entities[0].geometry
    assert shape.closed and len(shape.loops) == 2
    assert any(
        isinstance(edge.geometry, (kos.Circle, kos.Arc))
        for loop in shape.loops
        for edge in loop
    )
    cut = kos.loads(scene(FILL).replace(b"120.,80.", b"2.,5.")).to_paper()
    assert len(cut.entities[0].geometry.loops) == 1
    assert any(
        isinstance(s.geometry, kos.Arc)
        and abs(s.geometry.sweep) == pytest.approx(math.pi)
        for s in cut.entities[0].geometry.loops[0]
    )


def test_clip_polygon_can_create_two_filled_islands():
    entity = CROSS.replace(
        "#100=POLYLINE('',(#102,#103));",
        """#100=ANNOTATION_FILL_AREA('',(#106));
    #104=CARTESIAN_POINT('',(12.,6.));
    #105=CARTESIAN_POINT('',(-2.,6.));
    #106=POLYLINE('',(#102,#103,#104,#105,#102));""",
    )
    dr = mask(entity).to_paper()
    fill = dr.entities[0].geometry
    assert len(fill.loops) == 2
    assert all(
        len(loop[0].geometry.points) == 5 and loop[0].geometry.closed
        for loop in fill.loops
    )


def test_text_keeps_content_at_view_edge_and_rejects_disjoint_box():
    edge = kos.loads(scene(TEXT).replace(b"120.,80.", b"3.,5.")).to_paper()
    assert edge.diagnostics[0].code == "partial-text-clip"
    assert len(edge.entities) == 1
    outside = kos.loads(scene(TEXT).replace(b"120.,80.", b"1.,1.")).to_paper()
    assert not outside.entities and outside.outside_count == 1


def test_limits_and_missing_sheet_are_explicit():
    d = kos.loads(scene(LINE))
    with pytest.raises(ValueError, match="space"):
        d.to_drawing(space="unknown")
    for tolerance in [0, -1, math.nan, math.inf]:
        with pytest.raises(ValueError, match="clip_tolerance"):
            d.to_paper(clip_tolerance=tolerance)
    with pytest.raises(ValueError, match="sheet"):
        kos.loads(exchange()).to_paper()


@pytest.mark.parametrize("points", ["#1,#1", "#1,#102,#1", "#102,#103,#102"])
def test_zero_area_mask_does_not_hide_the_sheet(points):
    doc = mask(CROSS, f"#50=POLYLINE('',({points}));")
    paper = doc.to_paper()
    assert not paper.views[0].clip_valid
    assert paper.diagnostics[0].code == "invalid-clip"
    assert [e.geometry for e in paper.entities] == [kos.Line((0.0, 5.0), (12.0, 5.0))]
    assert 'id="shape0"' not in doc.to_svg()


def test_presentation_annotations_follow_view_without_camera_scale():
    data = scene(LINE + VIEWS, extra_sheet=",#58").replace(
        b"'Detail',(#55)", b"'Detail',(#55,#61)"
    )
    d = kos.loads(data)
    paper = d.to_paper(view_id=56)
    edge, annotation = paper.entities
    assert edge.geometry.end == pytest.approx((29.6, 10.3))
    assert annotation.source.view_id == 56 and annotation.source.view_index is None
    assert annotation.geometry == kos.Line((30.0, 10.0), (20.0, 40.0))
    assert not paper.diagnostics
    assert len(d.to_ir(view_id=56, validate=False).document["entities"]) == 1
    page = d.to_ir(space="layout", view_id=56, validate=False).document["layouts"][0]
    assert len(page["viewports"]) == 1
    assert page["entities"][0]["p2"] == [20.0, 40.0]


def test_drawing_sheet_layout_template_is_placed_once():
    data = (
        LINE
        + """
    #501=DRAWING_SHEET_LAYOUT('Frame',(#101),#9);
    #502=SYMBOL_REPRESENTATION_MAP(#3,#501);
    #503=MAPPED_ITEM('',#502,#505);
    #504=CARTESIAN_POINT('',(15.,17.));
    #505=AXIS2_PLACEMENT_2D('',#504,#2);
    """
    )
    doc = kos.loads(scene(data, extra_sheet=",#503"))
    paper = doc.to_paper()
    assert not paper.diagnostics
    model, border = paper.entities
    assert model.source.view_id == 10 and border.source.view_id is None
    assert border.source.placement_path == (503,)
    assert border.geometry == kos.Line((15.0, 17.0), (18.0, 21.0))
    page = doc.to_ir(space="layout", validate=False).document["layouts"][0]
    assert len(page["entities"]) == 1 and page["entities"][0]["p2"] == [18.0, 21.0]


@pytest.mark.parametrize("reverse", [False, True])
def test_ray_through_tangent_arc_endpoint_counts_the_adjacent_segment(reverse):
    # The arc leaves the vertex above y=3. The closing line approaches it
    # from below, so (5, 3) is a crossing for the entire boundary.
    shape = """
#50=COMPOSITE_CURVE('',(#51,#52),.U.);
#51=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.T.,#53);
#52=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.T.,#54);
#53=TRIMMED_CURVE('',#55,(PARAMETER_VALUE(4.71238898038469)),(PARAMETER_VALUE(6.283185307179586)),.T.,.PARAMETER.);
#54=POLYLINE('',(#58,#59,#60,#61,#62));
#55=CIRCLE('',#56,2.);
#56=AXIS2_PLACEMENT_2D('',#57,#2);
#57=CARTESIAN_POINT('',(5.,5.));
#58=CARTESIAN_POINT('',(7.,5.));
#59=CARTESIAN_POINT('',(7.,7.));
#60=CARTESIAN_POINT('',(1.,7.));
#61=CARTESIAN_POINT('',(1.,1.));
#62=CARTESIAN_POINT('',(5.,3.));
    """
    if reverse:
        shape = shape.replace(".CONTINUOUS.,.T.", ".CONTINUOUS.,.F.")
    doc = mask(CROSS.replace(",5.)", ",3.)"), shape)
    assert [e.geometry for e in doc.to_paper().entities] == [
        kos.Line((1.0, 3.0), (5.0, 3.0))
    ]


@pytest.mark.parametrize("offset", [0.0, 1e-11, 1e-6, -1e-8, -1e-4])
@pytest.mark.parametrize("radius_x", [5.0, 8.0])
def test_tangent_to_conic_never_keeps_an_entire_line(offset, radius_x):
    y = 12.0 + offset
    line = CROSS.replace("(-2.,5.)", f"(0.,{y})").replace("(12.,5.)", f"(100.,{y})")
    disk = DISK.replace("(5.,5.)", "(50.,7.)").replace("4.);", "5.);")
    if radius_x != 5.0:
        disk = disk.replace("CIRCLE('',#52,5.)", "ELLIPSE('',#52,8.,5.)")
    dr = mask(line, disk).to_paper()
    assert dr.clipped_count == 1
    if offset >= 0:
        assert dr.outside_count == 1 and not dr.entities
    else:
        (part,) = dr.entities
        dx = radius_x * math.sqrt(1 - ((y - 7) / 5) ** 2)
        assert part.geometry.start == pytest.approx((50 - dx, y), rel=0, abs=1e-9)
        assert part.geometry.end == pytest.approx((50 + dx, y), rel=0, abs=1e-9)


@pytest.mark.parametrize("width, radius", [(7, 5), (12, 11), (25, 13)])
@pytest.mark.parametrize("offset", [0.0, 1e-11, 1e-5, -1e-6])
def test_circle_externally_tangent_to_a_window(width, radius, offset):
    entity = f"""
    #100=CIRCLE('',#104,{radius}.);
    #101=STYLED_ITEM('Edges',(#35),#100);
    #102=CARTESIAN_POINT('',({width + radius + offset},40.));
    #104=AXIS2_PLACEMENT_2D('',#102,#2);
    """
    data = scene(entity).replace(b"120.,80.", f"{width}.,80.".encode())
    dr = kos.loads(data).to_paper()
    if offset >= 0:
        assert not dr.entities and dr.outside_count == 1
    else:
        (part,) = dr.entities
        assert isinstance(part.geometry, kos.Arc)
        assert part.geometry.sweep == pytest.approx(2 * math.acos(1 + offset / radius))


@pytest.mark.parametrize(("cx", "visible"), [(3.4, True), (3.8, False), (4.0, False)])
def test_text_box_encloses_intersection_of_round_mask_and_window(cx, visible):
    disk = DISK.replace("(5.,5.)", f"({cx},4.)").replace("#52,4.);", "#52,0.8);")
    data = (
        scene(TEXT + disk)
        .replace(b"#4,.T.,#5)", b"#4,.T.,#50)")
        .replace(b"120.,80.,#3", b"3.,8.,#3")
    )
    doc = kos.loads(data)
    dr = doc.to_paper()
    assert dr.clipped_count == 1 and dr.outside_count == int(not visible)
    assert bool(dr.entities) == visible
    assert ("partial-text-clip" in {d.code for d in dr.diagnostics}) == visible
    assert (
        bool(doc.to_ir(space="paper", validate=False).document["entities"]) == visible
    )


def test_coincident_masks_inside_text_still_expose_the_label():
    shape = """
    #50=POLYLINE('',(#1,#51,#52,#53,#1));
    #51=CARTESIAN_POINT('',(2.,0.));
    #52=CARTESIAN_POINT('',(2.,2.));
    #53=CARTESIAN_POINT('',(0.,2.));
    """
    label = TEXT.replace("(3.,4.)", "(1.,1.)").replace("8.,2.", "8.,4.")
    data = (
        scene(label + shape)
        .replace(b"#4,.T.,#5)", b"#4,.T.,#50)")
        .replace(b"120.,80.,#3", b"2.,2.,#3")
    )
    dr = kos.loads(data).to_paper()
    assert len(dr.entities) == 1 and dr.outside_count == 0
    assert [d.code for d in dr.diagnostics] == ["partial-text-clip"]


@pytest.mark.parametrize("dy", [0.0, 1e-8, -1e-8])
def test_tangent_quadratic_leaves_no_spurious_bezier_piece(dy):
    curve = f"""
    #100=BEZIER_CURVE('',2,(#102,#104,#103),.UNSPECIFIED.,.F.,.F.);
    #101=STYLED_ITEM('Edges',(#35),#100);
    #102=CARTESIAN_POINT('',(0.,{11 + dy}));
    #103=CARTESIAN_POINT('',(100.,{11 + dy}));
    #104=CARTESIAN_POINT('',(50.,{9 + dy}));
    """
    disk = DISK.replace("(5.,5.)", "(50.,8.)").replace("4.);", "2.);")
    dr = mask(curve, disk).to_paper()
    assert len(dr.entities) == int(dy < 0)
    if dy < 0:
        bez = dr.entities[0].geometry
        for p in (bez.control_points[0], bez.control_points[-1]):
            assert math.dist(p, (50.0, 8.0)) == pytest.approx(2.0, abs=1e-12)
        assert math.dist(bez.control_points[0], bez.control_points[-1]) > 0.0003


@pytest.mark.parametrize("gap", [0.0, 1e-8, -1e-8])
def test_external_conic_tangency_leaves_no_spurious_arcs(gap):
    circle = f"""
    #100=CIRCLE('',#104,1.);
    #101=STYLED_ITEM('Edges',(#35),#100);
    #102=CARTESIAN_POINT('',({34 + gap},40.));
    #104=AXIS2_PLACEMENT_2D('',#102,#2);
    """
    disk = DISK.replace("(5.,5.)", "(30.,40.)").replace("4.);", "3.);")
    dr = mask(circle, disk).to_paper()
    assert len(dr.entities) == int(gap < 0)
    if gap < 0:
        d = 4 + gap
        expected = 2 * math.acos((d * d + 1 - 9) / (2 * d))
        assert dr.entities[0].geometry.sweep == pytest.approx(expected)


@pytest.mark.parametrize("t", [0.02, 1 / 3, 0.74])
@pytest.mark.parametrize("gap", [0.0, 1e-10, -1e-10])
def test_off_center_quadratic_contact_and_tiny_real_intersections(t, gap):
    # y(u) = 41 + (u-t)^2 + gap touches a unit disk at parameter t.
    data = f"""
    #100=BEZIER_CURVE('',2,(#102,#104,#103),.UNSPECIFIED.,.F.,.F.);
    #101=STYLED_ITEM('Edges',(#35),#100);
    #102=CARTESIAN_POINT('',({60 - 100 * t},{41 + gap + t * t}));
    #103=CARTESIAN_POINT('',({160 - 100 * t},{41 + gap + (1 - t) ** 2}));
    #104=CARTESIAN_POINT('',({110 - 100 * t},{41 + gap + t * t - t}));
    """
    disk = DISK.replace("(5.,5.)", "(60.,40.)").replace("4.);", "1.);")
    dr = mask(data, disk).to_paper()
    assert len(dr.entities) == int(gap < 0)
    if gap < 0:
        ctrl = dr.entities[0].geometry.control_points
        assert ctrl[0][0] < 60 < ctrl[-1][0]
        assert math.dist(ctrl[0], ctrl[-1]) == pytest.approx(
            2 * math.sqrt(-2 * gap), rel=0.01
        )
