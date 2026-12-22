import math

import pytest
from kosdic_data import ARC, FILL, LINE, TEXT, scene

import ezkosdic as kos

ir = pytest.importorskip("cad2d_ir")
ezdxf = pytest.importorskip("ezdxf")


@pytest.mark.parametrize("blocks", [True, False])
@pytest.mark.parametrize(
    "body,kind", [(LINE, "LINE"), (ARC, "ARC"), (FILL, "HATCH"), (TEXT, "TEXT")]
)
def test_export_round_trip(tmp_path, blocks, body, kind):
    doc = kos.loads(scene(body))
    result = doc.to_ir(preserve_blocks=blocks)
    assert result.statistics == kos.Statistics(1, 0, 0, 0)
    data = result.document
    ir.validate_ir(data, strict_jsonschema=True)
    assert data["source"]["format"] == "unknown"
    assert data["source"]["metadata"]["format"] == "kosdic"
    assert data["header"]["units"] == "mm"
    assert data["header"]["angle_unit"] == "deg"
    assert bool(data["tables"]["blocks"]) == blocks
    if blocks:
        assert data["entities"][0]["kind"] == "INSERT"
        item = next(iter(data["tables"]["blocks"].values()))["entities"][0]
    else:
        item = data["entities"][0]
    assert item["kind"] == kind
    assert item["source"]["metadata"]["item_id"] == 101
    path = tmp_path / "단면.dxf"
    output = doc.write_dxf(path, preserve_blocks=blocks)
    assert output.data == path.read_bytes() and not output.warnings
    drawing = ezdxf.readfile(path)
    assert len(drawing.modelspace()) == 1
    (entity,) = drawing.query(kind)
    assert entity.dxf.layer == "Edges"
    if kind == "LINE":
        assert entity.dxf.start.isclose((0, 0, 0))
        assert entity.dxf.end.isclose((3, 4, 0))
        assert entity.dxf.color == 3
    elif kind == "ARC":
        assert entity.dxf.radius == pytest.approx(2.0)
        assert entity.dxf.start_angle == pytest.approx(270)
        assert entity.dxf.end_angle == pytest.approx(90)
    elif kind == "TEXT":
        assert entity.dxf.text == "실외±"
        assert entity.dxf.height == pytest.approx(2)
        assert entity.dxf.rotation == pytest.approx(90)
        assert entity.dxf.align_point.isclose((3, 4, 0))
    elif kind == "HATCH":
        assert entity.dxf.solid_fill
        assert [loop["is_outer"] for loop in item["loops"]] == [True, False]
        assert len(entity.paths) == 2
        assert all(
            v[2] == pytest.approx(math.tan(math.pi / 8))
            for v in entity.paths[1].vertices
        )
    audit = drawing.audit()
    assert not audit.errors and not audit.fixes


def test_reused_nested_blocks_have_same_flat_coordinates(tmp_path):
    # The inner model uses a mirrored nonuniform scale. Its parent is
    # placed twice, first with a rotation and then with a translation.
    doc = kos.loads(
        scene(
            LINE
            + """
    #50=DRAUGHTING_MODEL('Wrapper',(#25),#9);
    #51=REPRESENTATION_MAP(#4,#50);
    #52=SYMBOL_TARGET('',#53,2.,2.);
    #53=AXIS2_PLACEMENT_2D('',#54,#55);
    #54=CARTESIAN_POINT('',(17.,21.));
    #55=DIRECTION('',(0.,1.));
    #56=SYMBOL_TARGET('',#57,1.,1.);
    #57=AXIS2_PLACEMENT_2D('',#54,#2);
    #58=MAPPED_ITEM('',#51,#52);
    #59=MAPPED_ITEM('',#51,#56);
    #60=STYLED_ITEM('0',(#35),#58);
    #61=STYLED_ITEM('0',(#35),#59);
    """,
            root="#60,#61",
            scale="-1.,2.",
        )
    )
    drawing = doc.to_drawing()
    assert len(drawing.placements) == 4
    assert [e.source.placement_path for e in drawing.entities] == [(58, 24), (59, 24)]
    assert [e.geometry.end for e in drawing.entities] == [(1.0, 15.0), (14.0, 29.0)]
    assert len(doc.to_ir().document["tables"]["blocks"]) == 2
    for preserve in (True, False):
        path = tmp_path / f"nested-{preserve}.dxf"
        doc.write_dxf(path, preserve_blocks=preserve)
        dxf = ezdxf.readfile(path)
        from ezdxf.disassemble import recursive_decompose

        lines = list(recursive_decompose(dxf.modelspace()))
        assert len(lines) == 2
        for actual, expected in zip(lines, drawing.entities):
            assert actual.dxf.start.isclose((*expected.geometry.start, 0), abs_tol=1e-9)
            assert actual.dxf.end.isclose((*expected.geometry.end, 0), abs_tol=1e-9)


def test_hatch_repeat_vectors_survive_mirror_and_scale(tmp_path):
    doc = kos.loads(
        scene(
            FILL.replace(
                "FILL_AREA_STYLE('',(#106))", "FILL_AREA_STYLE('MyHatch',(#114))"
            )
            + """
    #114=FILL_AREA_STYLE_HATCHING('',#32,#115,#1,#1,0.);
    #115=ONE_DIRECTION_REPEAT_FACTOR('',#116);
    #116=VECTOR('',#117,2.);
    #117=DIRECTION('',(0.,1.));
    """,
            scale="-2.,3.",
        )
    )
    (fill,) = doc.to_drawing().entities
    assert not fill.geometry.solid
    (line,) = fill.geometry.pattern_lines
    assert line.offset == pytest.approx((0.0, 6.0))
    assert line.angle == pytest.approx(math.pi)
    path = tmp_path / "pattern.dxf"
    doc.write_dxf(path, preserve_blocks=False)
    (hatch,) = ezdxf.readfile(path).modelspace().query("HATCH")
    assert not hatch.dxf.solid_fill and hatch.dxf.pattern_name == "MyHatch"
    assert hatch.pattern.lines[0].angle == pytest.approx(180.0)
    assert tuple(hatch.pattern.lines[0].offset) == pytest.approx((0.0, 6.0))


def test_open_fill_and_unsupported_shapes_are_reported():
    doc = kos.loads(
        scene(
            FILL.replace("#112,#113,#1", "#112,#113")
            + """
    #114=SOMETHING_ELSE('Unknown');
    #115=STYLED_ITEM('',(#35),#114);
    """,
            items="#101,#115",
        )
    )
    assert doc.entity(114).record("SOMETHING_ELSE").parameters == ("Unknown",)
    result = doc.to_ir()
    assert result.statistics.skipped == 2
    assert {e.code for e in result.diagnostics} == {
        "open-fill",
        "unsupported-item",
        "export-skipped",
    }
    assert not result.document["entities"]


def test_mixed_paper_and_model_require_selection():
    doc = kos.loads(scene(LINE, extra_sheet=",#101"))
    assert len(doc.to_drawing().entities) == 2
    with pytest.raises(ValueError, match="Mixed model and paper"):
        doc.to_ir()
    assert len(doc.to_ir(view_id=10).document["entities"]) == 1


def test_two_sheets_are_never_merged_implicitly():
    doc = kos.loads(scene(LINE + "#120=DRAWING_SHEET_REVISION('Another',(#14),#9,'');"))
    assert len(doc.to_drawing().sheets) == 2
    with pytest.raises(ValueError, match="Select one"):
        doc.to_ir()
    assert len(doc.to_ir(sheet_id=120).document["entities"]) == 1


@pytest.mark.parametrize("blocks", [True, False])
def test_full_ellipse_stays_full_after_insert_expansion(tmp_path, blocks):
    from ezdxf.disassemble import recursive_decompose

    doc = kos.loads(
        scene("""
    #100=ELLIPSE('',#3,4.,3.);
    #101=STYLED_ITEM('Edges',(#35),#100);
    """)
    )
    path = tmp_path / "turn.dxf"
    result = doc.to_ir(preserve_blocks=blocks)
    path.write_bytes(result.to_dxf().data)
    (ellipse,) = recursive_decompose(ezdxf.readfile(path).modelspace())
    assert ellipse.dxftype() == "ELLIPSE"
    assert ellipse.construction_tool().param_span == math.tau
    assert ellipse.dxf.ratio == pytest.approx(0.75)


def test_hole_between_chord_and_arc():
    # Both inner holes sit outside the diamond through the four cardinal
    # points while being fully inside the circular boundary.
    doc = kos.loads(
        scene("""
    #100=ANNOTATION_FILL_AREA('',(#102,#103,#104));
    #101=STYLED_ITEM('Edges',(#35),#100);
    #102=CIRCLE('',#3,10.);
    #103=CIRCLE('',#105,0.2);
    #104=CIRCLE('',#106,0.2);
    #105=AXIS2_PLACEMENT_2D('',#107,#2);
    #106=AXIS2_PLACEMENT_2D('',#108,#2);
    #107=CARTESIAN_POINT('',(6.,6.));
    #108=CARTESIAN_POINT('',(-6.,-6.));
    """)
    )
    (item,) = doc.to_ir(preserve_blocks=False).document["entities"]
    assert [loop["is_outer"] for loop in item["loops"]] == [True, False, False]


def test_shear_is_reported_and_flattened_with_accurate_endpoints(tmp_path):
    doc = kos.loads(
        scene(
            LINE
            + """
    #50=DIRECTION('',(1.,1.));
    #51=AXIS2_PLACEMENT_2D('',#1,#50);
    """,
            origin="#51",
            scale="2.,3.",
        )
    )
    ir_data = doc.to_ir()
    assert not ir_data.document["tables"]["blocks"]
    assert [d.code for d in ir_data.diagnostics] == ["flattened-blocks"]
    path = tmp_path / "shear.dxf"
    doc.write_dxf(path)
    (line,) = ezdxf.readfile(path).modelspace()
    assert line.dxf.end.isclose((14 / math.sqrt(2), 3 / math.sqrt(2), 0))


def test_clipped_arc_does_not_round_to_equal_dxf_angles(tmp_path):
    # At x=0 the first visible sliver ends at 120 degrees. A 12-significant-
    # digit writer rounds both ends to 120, losing the directed interval.
    doc = kos.loads(
        scene("""
    #100=CIRCLE('',#104,10.);
    #101=STYLED_ITEM('Edges',(#35),#102);
    #102=TRIMMED_CURVE('',#100,(PARAMETER_VALUE(2.0943951023881953)),(PARAMETER_VALUE(4.4)),.T.,.PARAMETER.);
    #103=CARTESIAN_POINT('',(5.,20.));
    #104=AXIS2_PLACEMENT_2D('',#103,#2);
    """)
    )
    small, rest = doc.to_paper().entities
    assert 0 < small.geometry.sweep < 1e-11
    assert rest.geometry.sweep > 0.2
    path = tmp_path / "clip.dxf"
    doc.write_dxf(path, space="paper")
    first, second = ezdxf.readfile(path).modelspace().query("ARC")
    assert first.dxf.start_angle == math.degrees(small.geometry.start_angle)
    assert first.dxf.end_angle == math.degrees(small.geometry.end_angle)
    assert first.dxf.start_angle < first.dxf.end_angle
    assert second.dxf.start_angle == pytest.approx(240.0)


@pytest.mark.parametrize("blocks", [True, False])
@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("ellipse", [True, False])
def test_short_signed_conics_keep_their_dxf_parameters(
    tmp_path, blocks, direction, ellipse
):
    start = 2.5
    end = start + direction * 2e-12
    curve = "ELLIPSE('',#3,4.,2.)" if ellipse else "CIRCLE('',#3,4.)"
    doc = kos.loads(
        scene(f"""
    #100={curve};
    #101=STYLED_ITEM('Edges',(#35),#102);
    #102=TRIMMED_CURVE('',#100,(PARAMETER_VALUE({start})),(PARAMETER_VALUE({end})),
        .{"T" if direction > 0 else "F"}.,.PARAMETER.);
    """)
    )
    path = tmp_path / "short.dxf"
    doc.write_dxf(path, preserve_blocks=blocks)
    cad = ezdxf.readfile(path)
    (item,) = cad.query("ELLIPSE" if ellipse else "ARC")
    lo, hi = sorted((start, end))
    if ellipse:
        assert (item.dxf.start_param, item.dxf.end_param) == (lo, hi)
    else:
        assert (item.dxf.start_angle, item.dxf.end_angle) == pytest.approx(
            (math.degrees(lo), math.degrees(hi)), rel=0, abs=1e-13
        )
    audit = cad.audit()
    assert not audit.errors and not audit.fixes
