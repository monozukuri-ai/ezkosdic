import math

import pytest
from kosdic_data import ARC, FILL, LINE, TEXT, exchange, scene

import ezkosdic as kos

IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def test_sheet_to_line_does_not_duplicate_shape_set():
    data = scene(
        LINE
        + """
    #50=GEOMETRIC_CURVE_SET('',(#100));
    #51=SHAPE_REPRESENTATION('',(#50),#9);
    #52=REPRESENTATION_MAP(#3,#51);
    #53=MAPPED_ITEM('',#52,#3);
    """,
        items="#53,#101",
    )
    drawing = kos.loads(data).to_drawing()
    assert not drawing.diagnostics
    assert drawing.sheets == (kos.Sheet(15, "Main", (120.0, 80.0)),)
    assert (
        drawing.views[0].model_to_paper == IDENTITY and drawing.views[0].clip_id is None
    )
    assert [m.unit for m in drawing.definitions] == ["mm", "mm"]
    assert len(drawing.layers) == 1
    assert drawing.layers[0].name == "Edges" and drawing.layers[0].visible
    (line,) = drawing.entities
    assert line.kind == "line" and line.layer == "Edges"
    assert line.geometry == kos.Line((0.0, 0.0), (3.0, 4.0))
    assert line.source.sheet_id == 15 and line.source.view_id == 10
    assert line.source.model_id == 21 and line.source.placement_path == (24,)
    assert line.entity_id == 100 and line.source.item_id == 101
    assert line.style.line_type == "continuous"
    assert line.style.color == "green" and line.style.line_width == 0.25


def test_closed_polyline_and_direct_root():
    data = scene(
        """
    #100=POLYLINE('',(#1,#51,#52,#53,#1));
    #101=STYLED_ITEM('Edges',(#35),#100);
    #51=CARTESIAN_POINT('',(1.,0.));
    #52=CARTESIAN_POINT('',(1.,1.));
    #53=CARTESIAN_POINT('',(0.,1.));
    """,
        root="#101",
    )
    doc = kos.loads(data)
    assert doc.entity(100).references == (1, 51, 52, 53, 1)
    drawing = doc.to_drawing()
    assert not drawing.placements
    (poly,) = drawing.of_kind("POLYLINE")
    assert poly.geometry.closed and len(poly.geometry.points) == 5
    assert poly.geometry.points[0] == poly.geometry.points[-1]


def test_placement_base_point_rotation_and_multiple_references():
    doc = kos.loads(
        scene(
            LINE
            + """
    #50=CARTESIAN_POINT('',(1.,2.));
    #51=AXIS2_PLACEMENT_2D('',#50,#2);
    #52=PLANAR_BOX('',1.,1.,#51);
    #53=CARTESIAN_POINT('',(10.,20.));
    #54=DIRECTION('',(0.,5.));
    #55=AXIS2_PLACEMENT_2D('',#53,#54);
    #56=SYMBOL_TARGET('',#51,1.,1.);
    #57=MAPPED_ITEM('',#22,#56);
    #58=STYLED_ITEM('0',(#35),#57);
    """,
            root="#25,#58",
            origin="#52",
            target="#55",
            scale="2.,3.",
        )
    )
    drawing = doc.to_drawing()
    assert [p.definition_id for p in drawing.placements] == [21, 21]
    first, second = drawing.entities
    assert first.geometry == kos.Line((16.0, 18.0), (4.0, 24.0))
    assert second.geometry == kos.Line((0.0, 0.0), (3.0, 4.0))
    assert first.entity_id == second.entity_id
    assert first.source.placement_path != (second.source.placement_path)


def test_symbol_cycle_keeps_siblings():
    drawing = kos.loads(scene(LINE, items="#25,#101")).to_drawing()
    assert len(drawing.entities) == 1 and drawing.skipped_count == 1
    assert drawing.diagnostics[0].code == "cyclic-reference"


def test_hidden_items_and_frozen_layers():
    for data in (
        scene(LINE, hidden="#101"),
        scene(LINE, layer_flags=".F.,.T."),
        scene(LINE).replace(b".F.,$,1,#37", b".F.,(#10),1,#37"),
    ):
        doc = kos.loads(data)
        drawing = doc.to_drawing()
        assert not drawing.entities and drawing.hidden_count == 1
        (line,) = doc.to_drawing(include_hidden=True).entities
        assert not line.visible
    doc = kos.loads(scene(FILL, items="#101,#107", hidden="#107"))
    (fill,) = doc.to_drawing().entities
    assert fill.geometry.closed and fill.geometry.solid
    assert [loop[0].id for loop in fill.geometry.loops] == [102, 103]
    assert len(doc.to_drawing(include_hidden=True).entities) == 2


def test_arc_uses_sense_start_and_mirror_without_extra_basis():
    (normal,) = kos.loads(scene(ARC)).to_drawing().entities
    (mirrored,) = kos.loads(scene(ARC, scale="-1.,1.")).to_drawing().entities
    assert normal.geometry.start_angle == pytest.approx(1.5 * math.pi)
    assert normal.geometry.sweep == pytest.approx(math.pi)
    assert mirrored.geometry.sweep == pytest.approx(-math.pi)
    (nonuniform,) = kos.loads(scene(ARC, scale="2.,1.")).to_drawing().entities
    assert nonuniform.kind == "ellipse"
    assert nonuniform.geometry.axis_x == (4.0, 0.0) and nonuniform.geometry.axis_y == (
        0.0,
        2.0,
    )
    clockwise = ARC.replace(".T.,.PARAMETER.", ".F.,.PARAMETER.")
    (arc,) = kos.loads(scene(clockwise)).to_drawing().entities
    assert arc.geometry.sweep == pytest.approx(-math.pi)


def test_full_turn_and_cartesian_trim():
    for endpoints, span in [
        ("(PARAMETER_VALUE(0.)),(PARAMETER_VALUE(6.283185307179586))", math.tau),
        ("(#104),(#105)", math.pi / 2),
    ]:
        data = scene(f"""
        #100=CIRCLE('',#3,1.);
        #101=STYLED_ITEM('Edges',(#35),#102);
        #102=TRIMMED_CURVE('',#100,{endpoints},.T.,.CARTESIAN.);
        #104=CARTESIAN_POINT('',(1.,0.));
        #105=CARTESIAN_POINT('',(0.,1.));
        """)
        (arc,) = kos.loads(data).to_drawing().entities
        assert arc.kind == "arc" and arc.geometry.sweep == pytest.approx(span)


def test_composite_reversal_and_zero_radius_are_local():
    data = scene("""
    #100=POLYLINE('',(#1,#102));
    #101=STYLED_ITEM('Edges',(#35),#103);
    #102=CARTESIAN_POINT('',(3.,0.));
    #103=COMPOSITE_CURVE('',(#104,#105,#106),.U.);
    #104=COMPOSITE_CURVE_SEGMENT($,.F.,#100);
    #105=COMPOSITE_CURVE_SEGMENT($,.T.,#110);
    #106=COMPOSITE_CURVE_SEGMENT($,.T.,#109);
    #107=VECTOR('',#2,5.);
    #108=LINE('',#1,#107);
    #109=TRIMMED_CURVE('',#108,(PARAMETER_VALUE(0.)),(PARAMETER_VALUE(2.)),.T.,.PARAMETER.);
    #110=CIRCLE('',#3,0.);
    """)
    drawing = kos.loads(data).to_drawing()
    assert [e.geometry for e in drawing.entities] == [
        kos.Line((3, 0), (0, 0)),
        kos.Line((0, 0), (10, 0)),
    ]
    assert drawing.skipped_count == 1 and drawing.diagnostics[0].entity_id == 110


def test_korean_text_and_complex_style():
    drawing = kos.loads(scene(TEXT, scale="2.,2.")).to_drawing()
    (text,) = drawing.of_kind("text")
    g = text.geometry
    assert g.text == "실외±" and g.font == "Example.ttf" and g.name == "key;value"
    assert g.insert == (6.0, 8.0) and g.height == 4.0 and g.width_factor == 0.75
    assert g.extent == (16.0, 4.0) and g.alignment == "middleline centre"
    assert g.rotation == pytest.approx(math.pi / 2)
    assert text.style.color == "red" and g.style_name == "Plain"


def test_selection_and_recovery_have_explicit_diagnostics():
    doc = kos.loads(scene(LINE))
    for kwargs in [{"sheet_id": 999}, {"view_id": 999}]:
        with pytest.raises(kos.ParseError):
            doc.to_drawing(**kwargs)
    bare = kos.loads(exchange("#1=FOO(42);"))
    assert {d.code for d in bare.to_drawing().diagnostics} == {
        "empty-drawing",
        "missing-sheet",
    }
    orphan = kos.loads(scene(LINE.replace("(#1,#102)", "(#1,#999)")), strict=False)
    dr = orphan.to_drawing()
    assert not dr.entities
    assert {d.code for d in dr.diagnostics} == {
        "unresolved-reference",
        "invalid-geometry",
        "empty-drawing",
    }


@pytest.mark.parametrize("sense", ["T", "F"])
def test_repeated_segment_only_marks_a_proven_closed_path(sense):
    body = f"""
    #100=COMPOSITE_CURVE('',(#102,#103,#104,#102),.U.);
    #101=STYLED_ITEM('',(#35),#100);
    #102=COMPOSITE_CURVE_SEGMENT($,.{sense}.,#105);
    #103=COMPOSITE_CURVE_SEGMENT($,.{sense}.,#106);
    #104=COMPOSITE_CURVE_SEGMENT($,.{sense}.,#107);
    #105=POLYLINE('',(#1,#108));
    #106=POLYLINE('',(#108,#109));
    #107=POLYLINE('',(#109,#1));
    #108=CARTESIAN_POINT('',(1.,0.));
    #109=CARTESIAN_POINT('',(0.,1.));
    """
    doc = kos.loads(scene(body))
    assert doc.entity(100).references == (102, 103, 104, 102)
    drawing = doc.to_drawing()
    assert drawing.normalized_closures == 1
    assert [e.entity_id for e in drawing.entities] == [105, 106, 107]
    open_path = kos.loads(scene(body.replace("(#109,#1)", "(#109,#108)"))).to_drawing()
    assert open_path.normalized_closures == 0
    assert [e.entity_id for e in open_path.entities] == [105, 106, 107, 105]
    filled = kos.loads(
        scene(
            body
            + """
    #110=ANNOTATION_FILL_AREA('',(#100));
    #111=STYLED_ITEM('',(#35),#110);
    """,
            items="#111",
        )
    ).to_drawing()
    (fill,) = filled.of_kind("fill")
    assert fill.geometry.closed
    assert fill.geometry.reordered_loops == int(sense == "F")
    assert len(fill.geometry.loops[0]) == 3


@pytest.mark.parametrize("hidden", ["#37", "#10", "#15"])
def test_invisible_layer_view_and_sheet_hide_descendants(hidden):
    doc = kos.loads(scene(LINE, hidden=hidden))
    assert not doc.to_drawing().entities
    (line,) = doc.to_drawing(include_hidden=True).entities
    assert not line.visible


def test_unpresented_geometry_is_reported_and_preserved():
    data = scene(
        LINE
        + """
    #50=GEOMETRIC_CURVE_SET('',(#100,#54));
    #51=SHAPE_REPRESENTATION('',(#50),#9);
    #52=REPRESENTATION_MAP(#3,#51);
    #53=MAPPED_ITEM('',#52,#3);
    #54=CIRCLE('',#3,10.);
    """,
        items="#53,#101",
    )
    doc = kos.loads(data)
    drawing = doc.to_drawing()
    assert len(drawing.entities) == 1
    (issue,) = drawing.diagnostics
    assert issue.code == "unpresented-curve" and issue.entity_id == 54
    assert doc.ids("circle") == (54,)


def test_invalid_hatch_does_not_become_a_solid_or_partial_pattern():
    body = (
        FILL.replace("FILL_AREA_STYLE('',(#106))", "FILL_AREA_STYLE('Mix',(#114,#118))")
        + """
    #114=FILL_AREA_STYLE_HATCHING('',#32,#115,#1,#1,0.);
    #115=ONE_DIRECTION_REPEAT_FACTOR('',#116);
    #116=VECTOR('',#117,2.);
    #117=DIRECTION('',(0.,1.));
    #118=FILL_AREA_STYLE_HATCHING('',#32,#115,#1,#1,1.5707963267948966);
    """
    )
    doc = kos.loads(scene(body))
    drawing = doc.to_drawing()
    (fill,) = drawing.of_kind("fill")
    assert not fill.geometry.solid
    assert not fill.geometry.pattern_lines
    assert len(fill.geometry.loops) == 2
    assert drawing.diagnostics[0].code == "invalid-hatch"
    assert doc.to_ir(validate=False).statistics.skipped == 1


def test_unknown_units_are_visible_to_the_caller():
    data = (
        scene(LINE).replace(b".METRE.", b".OTHER.").replace(b".RADIAN.", b".UNKNOWN.")
    )
    doc = kos.loads(data)
    drawing = doc.to_drawing()
    assert {d.code for d in drawing.diagnostics} == {
        "unknown-length-unit",
        "assumed-radians",
    }
    assert doc.to_ir(validate=False).document["header"]["units"] == "unknown"


@pytest.mark.parametrize(("visible", "fixed"), [("T", "F"), ("F", "F"), ("F", "T")])
@pytest.mark.parametrize("complex_literal", [False, True])
def test_attribute_visibility_and_constant_flags_are_independent(
    visible, fixed, complex_literal
):
    name = f"CODE;Room;number;{visible};{fixed}"
    body = TEXT.replace("key;value", name).replace(
        "Edges;T", "Edges;T;Attribute_text_string"
    )
    if complex_literal:
        body = body.replace(
            f"TEXT_LITERAL_WITH_EXTENT('{name}',",
            f"(REPRESENTATION_ITEM('{name}')TEXT_LITERAL(",
        ).replace(
            ".RIGHT.,#104,#105);", ".RIGHT.,#104)TEXT_LITERAL_WITH_EXTENT(#105));"
        )
    doc = kos.loads(scene(body))
    shown = visible == "T"
    for extract in (doc.to_drawing, doc.to_paper):
        dr = extract()
        assert dr.hidden_count == int(not shown)
        assert len(dr.entities) == int(shown)
        (item,) = extract(include_hidden=True).entities
        assert item.visible == shown
        assert item.geometry.name == name
        assert item.geometry.attribute == kos.TextAttribute(
            "CODE", "Room;number", shown, fixed == "T"
        )
    assert ("실외±" in doc.to_svg()) == shown
    for space in ("model", "layout", "paper"):
        ir = doc.to_ir(space=space, preserve_blocks=False, validate=False)
        assert len(ir.document["entities"]) == int(shown)
        if shown:
            meta = ir.document["entities"][0]["metadata"]["kosdic"]
            assert meta["name"] == name
            assert meta["attribute"] == {
                "tag": "CODE",
                "prompt": "Room;number",
                "visible": True,
                "constant": False,
            }


@pytest.mark.parametrize(
    "marker, name",
    [
        ("Edges;T", "id;prompt;F;F"),
        ("Edges;T;Attribute_text_string", "id;prompt;F"),
        ("Edges;T;Attribute_text_string", "id;prompt;F;?"),
        ("Edges;T;Attribute_text_string", "id;prompt;?;T"),
    ],
)
def test_unmarked_or_malformed_text_flags_do_not_hide_a_literal(marker, name):
    body = TEXT.replace("key;value", name).replace("Edges;T", marker)
    doc = kos.loads(scene(body))
    (item,) = doc.to_drawing().entities
    assert item.visible and item.geometry.attribute is None
    assert item.geometry.name == name
