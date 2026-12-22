import io
import json
import math
from pathlib import Path
from xml.etree import ElementTree

import ezdxf
import pytest
from kosdic_data import DIMENSION, LEADER, LINE, lettering, scene
from test_paper import CROSS, DISK, NOTCH, VIEWS, mask, multi

import ezkosdic as kos

DEMO = Path(__file__).resolve().parents[1] / "examples" / "layout.stp"


def reopen(result):
    assert not result.warnings
    drawing = ezdxf.read(io.StringIO(result.data.decode(), newline=None))
    audit = drawing.audit()
    assert not audit.errors and not audit.fixes
    return drawing


def cameras(page):
    return [v for v in page.query("VIEWPORT") if v.dxf.id != 1]


def test_sheet_and_viewports_roundtrip_without_duplicate_model_geometry():
    d = multi()
    ir = d.to_ir(space="layout")
    assert len(ir.document["entities"]) == 1
    (layout,) = ir.document["layouts"]
    assert len(layout["entities"]) == 1
    assert len(layout["viewports"]) == 3
    assert layout["paper"]["size_mm"] == [120.0, 80.0]
    assert layout["metadata"]["kosdic"]["sheet"]["number"] == "A-1"
    dx = reopen(ir.to_dxf())
    assert dx.header["$TILEMODE"] == 0 and dx.layouts.names() == ["Model", "Main"]
    assert len(dx.modelspace()) == 1 and len(dx.layout().query("LINE")) == 1
    assert (dx.layout().dxf.paper_width, dx.layout().dxf.paper_height) == (120, 80)
    views = cameras(dx.layout())
    assert len(views) == 3
    paper = d.to_paper()
    for v, expected in zip(views, paper.entities):
        assert dx.layers.get(v.dxf.layer).dxf.plot == 0
        m = v.get_transformation_matrix()
        assert tuple(m.transform((3.0, 4.0, 0.0))) == pytest.approx(
            (*expected.geometry.end, 0.0)
        )
    assert views[1].dxf.view_twist_angle == 90
    flat = d.to_ir(space="paper")
    assert "layouts" not in flat.document and not flat.document["tables"]["blocks"]
    assert [row["p2"] for row in flat.document["entities"]] == [
        list(e.geometry.end) for e in paper.entities
    ]
    assert len(reopen(flat.to_dxf()).modelspace()) == 4


def test_multiple_sheets_duplicate_names_and_missing_size():
    extra = """
    #201=DRAWING_SHEET_REVISION('Main',(#14),#9,'rev2');
    #202=DRAWING_SHEET_REVISION('Model',(#14),#9,'');
    #203=PRESENTATION_SIZE(#201,#204);
    #204=PLANAR_BOX('',300.,200.,#3);
    """
    d = kos.loads(scene(LINE + extra))
    with pytest.raises(ValueError, match="Select one"):
        d.to_ir(space="paper")
    with pytest.raises(ValueError, match="Select one"):
        d.to_svg()
    result = d.to_ir(space="layout")
    pages = result.document["layouts"]
    assert [p["name"] for p in pages] == ["Main", "Main (2)", "Model (2)"]
    assert pages[1]["metadata"]["kosdic"]["sheet"]["revision"] == "rev2"
    assert "paper" not in pages[2]
    assert "missing-paper-size" in {d.code for d in result.diagnostics}
    dxf = result.to_dxf()
    assert [d.entity_id for d in dxf.diagnostics if d.code == "default-dxf-paper"] == [
        202
    ]
    dx = reopen(dxf)
    assert len(dx.modelspace()) == 1 and len(dx.layouts) == 4
    assert dx.layout("Main (2)").dxf.paper_width == 300.0
    assert [p.dxf.taborder for p in dx.layouts if p.name != "Model"] == [1, 2, 3]
    assert len(d.to_ir(space="layout", sheet_id=201).document["layouts"]) == 1


@pytest.mark.parametrize(("shape", "kind"), [(NOTCH, "LWPOLYLINE"), (DISK, "CIRCLE")])
def test_non_rectangular_viewport_uses_a_real_dxf_clipping_boundary(shape, kind):
    d = mask(CROSS, shape)
    dx = reopen(d.to_dxf(space="layout"))
    (v,) = cameras(dx.layout())
    assert v.has_extended_clipping_path
    edge = dx.entitydb[v.dxf.clipping_boundary_handle]
    assert edge.dxftype() == kind and edge.dxf.owner == v.dxf.owner
    assert edge.dxf.layer == v.dxf.layer
    assert v.dxf.handle in edge.get_reactors()
    if kind == "CIRCLE":
        assert edge.dxf.center == (5.0, 5.0, 0.0) and edge.dxf.radius == 4.0
    else:
        assert edge.closed and len(edge) == 8
    clean = reopen(d.to_dxf(space="layout", clip=False))
    assert not cameras(clean.layout())
    assert len(clean.layout().query("LINE")) == 1
    assert d.to_ir(space="paper").statistics.clipped == 1


def test_oblique_window_uses_polygon_and_twist():
    data = scene(LINE + VIEWS, extra_sheet=",#58").replace(
        b"#52=DIRECTION('',(0.,1.))", b"#52=DIRECTION('',(1.,1.))"
    )
    d = kos.loads(data)
    dx = reopen(d.to_dxf(space="layout"))
    v = cameras(dx.layout())[1]
    assert v.has_extended_clipping_path
    edge = dx.entitydb[v.dxf.clipping_boundary_handle]
    assert edge.closed and len(edge) == 4
    assert v.dxf.view_twist_angle == pytest.approx(45)
    assert tuple(v.get_transformation_matrix().transform((3, 4, 0))) == pytest.approx(
        (*d.to_paper().entities[1].geometry.end, 0.0)
    )


def test_two_models_are_isolated_by_viewport_layers():
    model = (
        VIEWS
        + """
    #65=CAMERA_USAGE(#6,#66);
    #66=DRAUGHTING_MODEL('Part B',(#67),#9);
    #67=CIRCLE('',#3,3.);
    """
    )
    data = scene(LINE + model, extra_sheet=",#58").replace(
        b"#55=CAMERA_IMAGE_2D_WITH_SCALE('',#12",
        b"#55=CAMERA_IMAGE_2D_WITH_SCALE('',#65",
    )
    d = kos.loads(data)
    dx = reopen(d.to_dxf(space="layout"))
    roots = list(dx.modelspace())
    assert len(roots) == 2 and roots[0].dxf.name != roots[1].dxf.name
    a, b = cameras(dx.layout())
    assert a.frozen_layers == [roots[1].dxf.layer]
    assert b.frozen_layers == [roots[0].dxf.layer]


def test_nonuniform_camera_flattens_one_image_and_keeps_the_other_native():
    data = scene(LINE + VIEWS, extra_sheet=",#58").replace(b"12.,8.,#3", b"24.,8.,#3")
    d = kos.loads(data)
    result = d.to_ir(space="layout")
    assert "paper-view" in {issue.code for issue in result.diagnostics}
    dx = reopen(result.to_dxf())
    assert len(cameras(dx.layout())) == 1
    (line,) = dx.layout().query("LINE")
    assert tuple(line.dxf.end) == pytest.approx((29.6, 10.6, 0.0))


def test_centimetres_preserve_source_and_normalize_layout_to_mm():
    d = kos.loads(scene(LINE, extra_sheet=",#101").replace(b".MILLI.", b".CENTI."))
    assert d.to_paper().sheets[0].size == (120.0, 80.0)
    assert d.to_ir(space="paper").document["header"]["units"] == "cm"
    dx = reopen(d.to_dxf(space="layout"))
    assert dx.layout().dxf.paper_width == 1200
    assert cameras(dx.layout())[0].get_scale() == 10
    assert dx.layout().query("LINE")[0].dxf.end == (30.0, 40.0, 0.0)


def test_layout_sample_preserves_detail_freezing_and_geometry(tmp_path):
    d = kos.readfile(DEMO)
    dr = d.to_paper()
    assert not dr.diagnostics and len(dr.views) == 2
    assert [c.labels for c in dr.callouts] == [("60",), ("90",), ("2x R6",)]
    assert dr.hidden_count == 3
    detail = [e.geometry for e in dr.entities if e.source.view_id == 21]
    assert detail[-2:] == [
        kos.Line((165.0, 45.0), (165.0, 107.0)),
        kos.Line((134.0, 76.0), (196.0, 76.0)),
    ]
    path = tmp_path / "sheet.dxf"
    result = d.write_dxf(path, space="layout", native_annotations=True)
    assert path.read_bytes() == result.data
    dx = reopen(result)
    a, b = cameras(dx.layout())
    assert a.frozen_layers == [] and b.frozen_layers == ["Dimensions"]
    assert b.get_scale() == pytest.approx(2.5)
    assert dx.entitydb[b.dxf.clipping_boundary_handle].dxf.radius == 31
    assert [dim.get_measurement() for dim in dx.modelspace().query("DIMENSION")] == [
        60.0,
        90.0,
    ]
    assert len(dx.modelspace().query("LEADER")) == 1
    assert len(dx.layout().query("TEXT")) == 11


@pytest.mark.parametrize("space", ["model", "layout", "paper"])
def test_editable_dimension_reuses_original_graphics_and_nominal_value(space):
    d = kos.loads(scene(DIMENSION))
    dx = reopen(d.to_dxf(space=space, native_annotations=True))
    (e,) = dx.query("DIMENSION")
    assert e.get_measurement() == 60
    assert e.dxf.text == "60 REF"
    assert e.dxf.text_midpoint == (40.0, 26.0, 0.0)
    assert [p.dxftype() for p in e.get_geometry_block()] == [
        "LINE",
        "LINE",
        "LINE",
        "TEXT",
        "HATCH",
        "HATCH",
    ]
    tags = e.get_xdata("EZKOSDIC")
    assert json.loads(tags[2].value) == {
        "id": 138,
        "value": 0.0,
        "unit_id": 7,
        "lower": -0.1,
        "upper": 0.2,
    }
    assert not reopen(d.to_dxf(space=space)).query("DIMENSION")


def test_editable_leader_preserves_vertices_and_arrow_graphics():
    d = kos.loads(scene(LEADER))
    dx = reopen(d.to_dxf(native_annotations=True, preserve_blocks=False))
    (leader,) = dx.modelspace().query("LEADER")
    assert list(leader.vertices) == [
        (15.0, 15.0, 0.0),
        (35.0, 35.0, 0.0),
        (55.0, 35.0, 0.0),
    ]
    assert not leader.dxf.has_arrowhead and not leader.dxf.has_hookline
    assert len(dx.modelspace().query("LWPOLYLINE")) == 1
    assert dx.modelspace().query("TEXT")[0].dxf.text == "A"


def test_angular_dimension_uses_source_arc():
    data = DIMENSION.replace("LINEAR_DIMENSION", "ANGULAR_DIMENSION").replace(
        "#107=POLYLINE('',(#114,#115));",
        """#107=TRIMMED_CURVE('',#158,(PARAMETER_VALUE(0.)),(PARAMETER_VALUE(1.5707963267948966)),.T.,.PARAMETER.);
        #158=CIRCLE('',#3,40.);""",
    )
    dx = reopen(kos.loads(scene(data)).to_dxf(native_annotations=True))
    (dim,) = dx.query("DIMENSION")
    assert dim.dimtype == 5 and dim.get_measurement() == pytest.approx(90)
    assert len(dim.get_geometry_block().query("ARC")) == 1


def test_svg_live_text_and_nested_masks(tmp_path):
    doc = kos.readfile(DEMO)
    path = tmp_path / "sheet.svg"
    doc.write_svg(path)
    root = ElementTree.fromstring(path.read_bytes())
    ns = {"s": "http://www.w3.org/2000/svg"}
    assert root.get("width") == "210mm" and root.get("height") == "148mm"
    assert len(root.findall(".//s:clipPath", ns)) == 3
    detail = root.find(".//s:g[@data-view='21']", ns)
    assert detail.find("s:g/s:g", ns).get("clip-path") == "url(#shape1)"
    assert root.find(".//s:clipPath[@id='shape1']/s:path", ns).get("d").count("A") == 2
    assert not detail.findall(".//s:text", ns)
    assert "60" in {e.text for e in root.findall(".//s:text", ns)}
    assert "clipPath" not in doc.to_svg(clip=False)
    unsafe = kos.loads(scene(LEADER.replace("'A'", "'<g>&'")))
    assert "&lt;g&gt;&amp;" in unsafe.to_svg()
    with pytest.raises(ValueError, match="positive"):
        kos.loads(scene(LINE).replace(b"120.,80.", b"0.,80.")).to_svg()


@pytest.mark.parametrize("value", [0.0, -math.inf, math.nan])
def test_layout_rejects_invalid_tolerance(value):
    with pytest.raises(ValueError, match="clip_tolerance"):
        multi().to_ir(space="layout", clip_tolerance=value)


@pytest.mark.parametrize(
    "basis, width",
    [
        ("CIRCLE('',#52,4.)", 8.0),
        ("ELLIPSE('',#52,6.,4.)", 12.0),
    ],
)
def test_shape_only_viewport_can_extend_outside_its_image_box(basis, width):
    shape = DISK.replace("CIRCLE('',#52,4.)", basis).replace("(5.,5.)", "(130.,5.)")
    d = mask(
        CROSS.replace("(-2.,5.)", "(121.,5.)").replace("(12.,5.)", "(139.,5.)"),
        shape,
        window=False,
    )
    (segment,) = d.to_paper().entities
    assert segment.geometry.start == pytest.approx((130 - width / 2, 5.0))
    dx = reopen(d.to_dxf(space="layout"))
    (viewport,) = cameras(dx.layout())
    assert viewport.dxf.width == pytest.approx(width)
    assert viewport.dxf.center == (130, 5, 0)
    assert viewport.get_scale() == pytest.approx(1.0)
    assert viewport.has_extended_clipping_path
    assert tuple(
        viewport.get_transformation_matrix().transform((130, 5, 0))
    ) == pytest.approx((130, 5, 0))


def test_mixed_ellipse_clip_respects_requested_tolerance():
    shape = DISK.replace("CIRCLE('',#52,4.)", "ELLIPSE('',#52,6.,4.)")
    doc = mask(CROSS, shape)
    counts = []
    for tol in (0.1, 0.001):
        result = doc.to_dxf(space="layout", clip_tolerance=tol)
        assert "sampled-clip" in {di.code for di in result.diagnostics}
        dx = reopen(result)
        (viewport,) = cameras(dx.layout())
        polyline = dx.entitydb[viewport.dxf.clipping_boundary_handle]
        assert polyline.dxftype() == "LWPOLYLINE" and polyline.closed
        assert min(x for x, *_ in polyline) == pytest.approx(0.0, abs=1e-8)
        counts.append(len(polyline))
    assert counts[1] > 5 * counts[0]
    assert "sampled-clip" not in {
        di.code for di in doc.to_ir(space="layout", clip=False).diagnostics
    }


@pytest.mark.parametrize(
    "space,blocks,measurement",
    [
        ("model", True, 60.0),
        ("model", False, 0.06),
        ("paper", True, 0.06),
        ("layout", True, 60.0),
    ],
)
def test_dimension_text_and_geometric_measurement_in_a_scaled_block(
    space, blocks, measurement
):
    doc = kos.loads(scene(DIMENSION, scale="0.001,0.001"))
    dx = reopen(
        doc.to_dxf(space=space, preserve_blocks=blocks, native_annotations=True)
    )
    (dim,) = dx.query("DIMENSION")
    assert dim.dxf.text == "60 REF" and dim.get_measurement() == pytest.approx(
        measurement
    )
    assert json.loads(dim.get_xdata("EZKOSDIC")[2].value)["value"] == 0.0
    scale = measurement / 60.0
    style = dim.override().dimstyle_attribs
    assert style["dimtxt"] == pytest.approx(3.0 * scale)
    assert style["dimasz"] == pytest.approx(3.75 * scale)
    assert style["dimexe"] == pytest.approx(2.0 * scale)
    assert dx.header["$DIMASZ"] == pytest.approx(3.75 * scale)
    if space != "paper" and blocks:
        assert dx.modelspace().query("INSERT")[0].dxf.xscale == 0.001


@pytest.mark.parametrize(
    "subtype,dimtype", [("RADIUS_DIMENSION", 4), ("DIAMETER_DIMENSION", 3)]
)
def test_native_radial_dimension_uses_associated_points(subtype, dimtype):
    body = DIMENSION.replace("LINEAR_DIMENSION", subtype).replace(
        "#102,#103,#104)", "#104)"
    )
    doc = kos.loads(scene(body))
    (dim,) = reopen(doc.to_dxf(native_annotations=True)).query("DIMENSION")
    assert dim.dimtype == dimtype and dim.get_measurement() == 60
    assert dim.dxf.defpoint == (10.0, 10.0, 0.0)
    assert dim.dxf.defpoint4 == (70.0, 10.0, 0.0)


def test_native_annotation_fallback_keeps_visible_graphics():
    doc = kos.loads(scene(DIMENSION.replace("LINEAR_DIMENSION", "ANGULAR_DIMENSION")))
    result = doc.to_dxf(native_annotations=True, preserve_blocks=False)
    assert "native-annotation-fallback" in {di.code for di in result.diagnostics}
    model = reopen(result).modelspace()
    assert not model.query("DIMENSION") and len(model.query("LINE")) == 3
    assert model.query("TEXT")[0].dxf.text == "60 REF"


def test_paper_and_model_dimension_instances_do_not_share_reference_points():
    data = scene(DIMENSION + "\n#77=PLANAR_BOX('',240.,80.,#3);", root="#101").replace(
        b"#12,#4", b"#12,#77"
    )
    result = kos.loads(data).to_dxf(space="layout", native_annotations=True)
    doc = reopen(result)
    assert not cameras(doc.layout())
    (local,) = doc.modelspace().query("DIMENSION")
    (stretched,) = doc.layout().query("DIMENSION")
    assert local.get_measurement() == 60
    assert stretched.get_measurement() == 120
    assert local.dxf.text == stretched.dxf.text == "60 REF"
    assert local.override().dimstyle_attribs["dimasz"] == 3.75
    assert stretched.override().dimstyle_attribs["dimasz"] == 7.5
    assert doc.header.get("$DIMASZ") is None
    assert doc.header["$DIMTXT"] == 3.0


def test_leader_strokes_survive_dimstyle_defaults():
    doc = kos.readfile(DEMO)
    drawing = reopen(doc.to_dxf(space="layout", native_annotations=True))
    (leader,) = drawing.modelspace().query("LEADER")
    lines = list(leader.virtual_entities())
    assert len(lines) == 2
    assert all(line.dxf.lineweight == leader.dxf.lineweight == 18 for line in lines)
    assert all(line.dxf.true_color == leader.dxf.true_color for line in lines)


def test_disjoint_clip_regions_reuse_one_model_with_two_viewports():
    source = (
        scene(
            CROSS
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
    d = kos.loads(source)
    result = d.to_ir(space="layout")
    assert not result.diagnostics
    page = result.document["layouts"][0]
    assert not page["entities"]
    assert [v["metadata"]["kosdic"]["component"] for v in page["viewports"]] == [1, 2]
    dx = reopen(result.to_dxf())
    (insert,) = dx.modelspace()
    (line,) = insert.virtual_entities()
    assert (
        line.dxftype() == "LINE"
        and line.dxf.start == (-2, 5, 0)
        and line.dxf.end == (12, 5, 0)
    )
    views = sorted(cameras(dx.layout()), key=lambda v: v.dxf.center.x)
    assert len(views) == 2
    for v, x in zip(views, [1.5, 8.5]):
        assert v.has_extended_clipping_path and v.dxf.width == pytest.approx(3)
        assert v.dxf.center.x == pytest.approx(x)
        assert tuple(
            v.get_transformation_matrix().transform((3, 5, 0))
        ) == pytest.approx((3, 5, 0))


def test_view_selection_omits_unrelated_sheets_and_keeps_repeat_placements():
    extra = (
        LINE
        + VIEWS
        + """
    #201=DRAWING_SHEET_REVISION('Second',(#58,#59),#9,'rev2');
    #202=PRESENTATION_SIZE(#201,#4);
    """
    )
    d = kos.loads(scene(extra))
    assert [s.id for s in d.to_paper(view_id=56).sheets] == [201]
    assert len(d.to_ir(space="paper", view_id=56).document["entities"]) == 2
    assert "<svg" in d.to_svg(view_id=56)
    dx = reopen(d.to_dxf(space="layout", view_id=56))
    assert dx.layouts.names() == ["Model", "Second"]
    assert dx.layout().name == "Second" and len(cameras(dx.layout())) == 2
    both = kos.loads(scene(extra, extra_sheet=",#58"))
    assert [s.id for s in both.to_paper(view_id=56).sheets] == [15, 201]
    with pytest.raises(ValueError, match="Select one"):
        both.to_svg(view_id=56)
    with pytest.raises(ValueError, match="view not found"):
        d.to_paper(sheet_id=15, view_id=56)


@pytest.mark.parametrize("space", ["model", "paper", "layout"])
@pytest.mark.parametrize(
    ("prefix", "code", "factor"),
    [
        (b".MICRO.", 13, 0.001),
        (b".MILLI.", 4, 1),
        (b".CENTI.", 5, 10),
        (b"$", 6, 1000),
        (b".KILO.", 7, 1e6),
    ],
)
def test_dxf_header_keeps_model_units_and_paper_uses_mm(space, prefix, code, factor):
    doc = kos.loads(scene(LINE).replace(b".MILLI.", prefix))
    result = doc.to_ir(space=space, preserve_blocks=False)
    dx = reopen(result.to_dxf())
    assert dx.header["$INSUNITS"] == code
    assert dx.modelspace().query("LINE")[0].dxf.end == (3.0, 4.0, 0.0)
    if space == "layout":
        assert dx.layout().dxf.paper_width == pytest.approx(120 * factor)
        assert cameras(dx.layout())[0].get_scale() == pytest.approx(factor)
    if space == "paper":
        assert dx.header["$TILEMODE"] == 1 and not cameras(dx.layout())
        assert dx.header["$LIMMAX"] == (120, 80)
        assert dx.header["$PLIMMIN"] == (0, 0)
        assert dx.header["$PLIMMAX"] == pytest.approx((120 * factor, 80 * factor))
        assert dx.header["$EXTMAX"] == (3, 4, 0)
        msp = dx.modelspace().dxf
        assert msp.paper_width == pytest.approx(120 * factor)
        assert msp.paper_height == pytest.approx(80 * factor)
        assert msp.plot_type == 2
        assert msp.scale_numerator / msp.scale_denominator == pytest.approx(factor)


@pytest.mark.parametrize("auto", [False, True])
def test_flattened_insert_inherits_view_specific_layer_freeze(auto):
    extra = (
        LINE
        + VIEWS
        + """
    #201=PRESENTATION_LAYER_ASSIGNMENT('Frames',$,(#25));
    #202=LAYER_PROPERTIES(.F.,(#56),2,#201,.T.,.T.);
    #203=DIRECTION('',(1.,1.));
    #204=AXIS2_PLACEMENT_2D('',#1,#203);
    """
    )
    data = scene(
        extra,
        root="#25,#101",
        extra_sheet=",#58",
        origin="#204" if auto else "#4",
        scale="2.,1." if auto else "1.,1.",
    )
    doc = kos.loads(data)
    result = doc.to_ir(space="layout", preserve_blocks=auto)
    assert ("flattened-blocks" in {d.code for d in result.diagnostics}) == auto
    dx = reopen(result.to_dxf())
    a, b = cameras(dx.layout())
    assert not dx.modelspace().query("INSERT")
    assert len(dx.modelspace().query("LINE")) == 2
    assert not a.frozen_layers
    assert "Edges" not in b.frozen_layers
    frozen = [e.dxf.layer in b.frozen_layers for e in dx.modelspace().query("LINE")]
    assert frozen == [True, False]
    assert [item.source.view_id for item in doc.to_paper().entities] == [10, 10, 56]


def test_koscad_zero_view_axis_with_distinct_model_image_and_sheet_frames():
    data = (
        scene(
            LINE
            + """
    #200=CARTESIAN_POINT('',(8.,12.));
    #201=AXIS2_PLACEMENT_2D('',#200,#2);
    #202=PLANAR_BOX('',60.,40.,#201);
    #203=DIRECTION('',(0.,0.));
    #204=AXIS2_PLACEMENT_2D('',#1,#203);
    #205=CARTESIAN_POINT('',(2.,3.));
    #206=AXIS2_PLACEMENT_2D('',#205,#2);
    #207=PLANAR_BOX('',6.,4.,#206);
    #208=CARTESIAN_POINT('',(1.,1.));
    #209=AXIS2_PLACEMENT_2D('',#208,#2);
    #210=PLANAR_BOX('',200.,100.,#209);
    """,
            origin="#3",
        )
        .replace(b"#4,.T.,#5", b"#207,.T.,#5")
        .replace(b"#12,#4", b"#12,#202")
        .replace(b"#3,#10", b"#204,#10")
        .replace(b"#13,#3", b"#13,#201")
        .replace(b"#15,#4", b"#15,#210")
    )
    d = kos.loads(data)
    dr = d.to_paper()
    assert not dr.diagnostics
    assert dr.views[0].window == ((7, 11), (67, 11), (67, 51), (7, 51))
    assert dr.views[0].model_to_paper == (10, 0, 0, 10, -13, -19)
    assert dr.entities[0].geometry.end == (17, 21)
    dx = reopen(d.to_dxf(space="layout"))
    (v,) = cameras(dx.layout())
    assert v.get_scale() == 10
    assert tuple(v.get_transformation_matrix().transform((3, 4, 0))) == pytest.approx(
        (17, 21, 0)
    )
    svg = ElementTree.fromstring(d.to_svg())
    line = svg.find(".//{*}path[@data-entity='100']")
    assert line is not None and line.get("d") == "M-13 -19L17 21"


@pytest.mark.parametrize("keep", [True, False])
@pytest.mark.parametrize("freeze_group", [True, False])
def test_dimension_and_extension_layer_freezes_are_independent(keep, freeze_group):
    data = scene(
        DIMENSION
        + VIEWS
        + """
    #201=PRESENTATION_LAYER_ASSIGNMENT('Extensions',$,(#102,#103));
    #202=LAYER_PROPERTIES(.F.,$,2,#201,.T.,.T.);
    """,
        extra_sheet=",#58",
    )
    if freeze_group:
        data = data.replace(b".F.,$,1,#37", b".F.,(#56),1,#37")
    else:
        data = data.replace(b".F.,$,2,#201", b".F.,(#56),2,#201")
    d = kos.loads(data)
    dx = reopen(d.to_dxf(space="layout", preserve_blocks=keep, native_annotations=True))
    (dim,) = dx.query("DIMENSION")
    assert dim.dxf.layer == "Edges"
    assert dim.get_measurement() == 60
    normal, detail = cameras(dx.layout())
    assert normal.frozen_layers == []
    assert (dim.dxf.layer in detail.frozen_layers) == freeze_group
    first = dim.get_geometry_block().query("LINE")[0]
    assert first.dxf.layer in detail.frozen_layers
    roles = {e.source.role for e in d.to_paper().entities if e.source.view_id == 56}
    assert roles == (
        set() if freeze_group else {"dimension_line", "text", "terminator"}
    )


def test_flattened_nested_layer_freezing_does_not_hide_a_named_sibling():
    data = scene(
        LINE
        + VIEWS
        + """
    #201=PRESENTATION_LAYER_ASSIGNMENT('Frame',$,(#25));
    #202=LAYER_PROPERTIES(.F.,(#10),2,#201,.T.,.T.);
    #203=PRESENTATION_LAYER_ASSIGNMENT('KOSDIC_1_Edges',$,(#204));
    #204=STYLED_ITEM('KOSDIC_1_Edges',(#35),#100);
    #205=LAYER_PROPERTIES(.F.,$,3,#203,.T.,.T.);
    #206=DRAUGHTING_MODEL('Nested',(#25),#9);
    #207=REPRESENTATION_MAP(#3,#206);
    #208=MAPPED_ITEM('',#207,#23);
    #209=STYLED_ITEM('Outer',(#35),#208);
    #210=PRESENTATION_LAYER_ASSIGNMENT('Outer',$,(#209));
    #211=LAYER_PROPERTIES(.F.,(#56),4,#210,.T.,.T.);
    """,
        root="#209,#204",
        extra_sheet=",#58",
    )
    doc = kos.loads(data)
    dx = reopen(doc.to_dxf(space="layout", preserve_blocks=False))
    names = [e.dxf.layer for e in dx.modelspace().query("LINE")]
    assert len(set(names)) == 2 and names[1] == "KOSDIC_1_Edges"
    for v in cameras(dx.layout()):
        assert names[0] in v.frozen_layers and names[1] not in v.frozen_layers
    assert [e.source.item_id for e in doc.to_paper().entities] == [204, 204]


@pytest.mark.parametrize("space", ["model", "paper", "layout"])
@pytest.mark.parametrize("blocks", [True, False])
def test_invisible_attribute_is_absent_from_dxf_with_its_sibling_visible(space, blocks):
    body = (
        LINE
        + """
    #201=ANNOTATION_TEXT_OCCURRENCE('Edges;T;Attribute_text_string',(#35),#202);
    #202=TEXT_LITERAL_WITH_EXTENT('CODE;Caption;F;T','SECRET',#3,'baseline left',.RIGHT.,#203,#204);
    #203=PRE_DEFINED_TEXT_FONT('sans-serif');
    #204=PLANAR_EXTENT('',12.,2.);
    """
    )
    doc = kos.loads(scene(body, items="#101,#201"))
    dx = reopen(doc.to_dxf(space=space, preserve_blocks=blocks))
    assert not dx.query("TEXT")
    assert len(dx.query("LINE")) == 1
    assert "SECRET" not in doc.to_svg()


def test_svg_uses_the_character_box_for_a_short_attribute_and_keeps_source_extent():
    body = """
    #101=ANNOTATION_TEXT_OCCURRENCE('Edges;T;Attribute_text_string',(#102),#103);
    #102=PRESENTATION_STYLE_ASSIGNMENT((#104));
    #103=TEXT_LITERAL_WITH_EXTENT('TITLE_FIELD;Type;T;F','S',#3,'middleline centre',.RIGHT.,#105,#106);
    #104=(TEXT_STYLE('Label',#107)TEXT_STYLE_WITH_BOX_CHARACTERISTICS((BOX_HEIGHT(0.0035),BOX_WIDTH(0.0028)))TEXT_STYLE_WITH_SPACING(LENGTH_MEASURE(0.001)));
    #105=PRE_DEFINED_TEXT_FONT('sans-serif');
    #106=PLANAR_EXTENT('',0.031,0.0035);
    #107=TEXT_STYLE_FOR_DEFINED_FONT(#30);
    """
    d = kos.loads(scene(body))
    (item,) = d.to_drawing().entities
    assert item.geometry.extent == (0.031, 0.0035)
    assert item.geometry.attribute.tag == "TITLE_FIELD"
    root = ElementTree.fromstring(d.to_svg())
    node = root.find(".//{*}text")
    assert node is not None and node.text == "S"
    assert "textLength" not in node.attrib and "letter-spacing" not in node.attrib
    assert node.get("style") == "font-size-adjust:cap-height 1"
    assert node.get("dominant-baseline") == "alphabetic"
    assert float(node.get("y")) == float(node.get("font-size")) / 2
    assert node.get("transform").endswith(" scale(3.5e-05) scale(0.8 1)")


def test_svg_dimension_retains_explicit_advance_and_anchor_under_scaling():
    doc = kos.readfile(DEMO)
    nodes = ElementTree.fromstring(doc.to_svg()).findall(".//{*}text")
    label = next(n for n in nodes if n.text == "60")
    assert label.get("text-anchor") == "middle"
    assert label.get("transform") == "matrix(1 0 0 -1 64 115.7) scale(0.035)"
    assert float(label.get("textLength")) * 0.035 == pytest.approx(4.2)
    assert float(label.get("font-size")) * 0.035 == pytest.approx(3.5)


@pytest.mark.parametrize(("source_width", "expected"), [(18.0, 6.0), (4.0, 4.0)])
def test_svg_attribute_advance_corrects_only_oversized_tag_widths(
    source_width, expected
):
    body = f"""
    #101=ANNOTATION_TEXT_OCCURRENCE('Edges;T;Attribute_text_string',(#102),#103);
    #102=PRESENTATION_STYLE_ASSIGNMENT((#104));
    #103=TEXT_LITERAL_WITH_EXTENT('REV_NO;Revision;T;F','02',#3,'middleline right',.RIGHT.,#105,#106);
    #104=(TEXT_STYLE('Label',#107)TEXT_STYLE_WITH_BOX_CHARACTERISTICS((BOX_HEIGHT(4.),BOX_WIDTH(4.)))TEXT_STYLE_WITH_SPACING(LENGTH_MEASURE(1.)));
    #105=PRE_DEFINED_TEXT_FONT('sans-serif');
    #106=PLANAR_EXTENT('',{source_width},4.);
    #107=TEXT_STYLE_FOR_DEFINED_FONT(#30);
    """
    d = kos.loads(scene(body))
    (item,) = d.to_drawing().entities
    assert item.geometry.extent == (source_width, 4.0)
    node = ElementTree.fromstring(d.to_svg()).find(".//{*}text")
    assert "".join(node.itertext()) == "02" and node.get("text-anchor") == "end"
    assert "dx" not in node.attrib and node.get("letter-spacing") == "25"
    assert node[0].text == "2" and node[0].get("letter-spacing") == "0"
    assert float(node.get("textLength")) * 0.04 == pytest.approx(expected)
    original = kos.loads(scene(body.replace(";Attribute_text_string", "")))
    text = ElementTree.fromstring(original.to_svg()).find(".//{*}text")
    assert float(text.get("textLength")) * 0.04 == pytest.approx(source_width)


@pytest.mark.parametrize("native", [False, True])
def test_flattened_assembly_reopens_in_model_space_with_physical_plot_limits(native):
    doc = kos.readfile(DEMO)
    result = doc.to_dxf(space="paper", native_annotations=native)
    dx = reopen(result)
    assert dx.header["$TILEMODE"] == 1
    assert dx.header["$LIMMAX"] == dx.header["$PLIMMAX"] == (210.0, 148.0)
    assert dx.header["$EXTMIN"] == (5.0, 5.0, 0.0)
    assert dx.header["$EXTMAX"] == (205.0, 143.0, 0.0)
    assert not cameras(dx.layout())
    assert len(dx.modelspace().query("DIMENSION")) == (2 if native else 0)
    assert len(dx.modelspace().query("LEADER")) == int(native)
    assert not any(d.code == "default-dxf-paper" for d in result.diagnostics)


def test_missing_print_size_is_reported_for_flattened_dxf():
    doc = kos.loads(scene(LINE).replace(b"#16=PRESENTATION_SIZE(#15,#4);", b""))
    result = doc.to_dxf(space="paper")
    assert [
        d.entity_id for d in result.diagnostics if d.code == "default-dxf-paper"
    ] == [15]
    (line,) = reopen(result).modelspace().query("LINE")
    assert line.dxf.end == (3, 4, 0)


def test_uniform_dimension_style_defaults_and_distinct_extension_offsets():
    dx = reopen(kos.readfile(DEMO).to_dxf(space="paper", native_annotations=True))
    dims = list(dx.modelspace().query("DIMENSION"))
    assert dx.header["$DIMASZ"] == 4.125
    assert dx.header["$DIMTXT"] == 3.5
    assert dx.dimstyles.get("Standard").dxf.dimtxsty == "Dimensions"
    assert dx.header["$DIMEXE"] == 2
    for dim in dims:
        style = dim.override().dimstyle_attribs
        assert style["dimasz"] == 4.125
        assert style["dimtxt"] == 3.5
        assert style["dimtxsty"] == "Dimensions"
        assert style["dimexe"] == 2
        assert dim.has_xdata("EZKOSDIC")
    assert [d.override().dimstyle_attribs["dimexo"] for d in dims] == [11.0, 1.0]
    assert dx.header.get("$DIMEXO") is None


@pytest.mark.parametrize("space", ["model", "paper", "layout"])
def test_dimension_regeneration_preserves_distinct_mapped_fonts(space):
    data = DEMO.read_bytes().replace(
        b"'90',#394,'middleline centre',.RIGHT.,#60)",
        b"'90',#394,'middleline centre',.RIGHT.,#6100)",
    )
    doc = kos.loads(
        data.replace(b"#64=", b"#6100=PRE_DEFINED_TEXT_FONT('Batang');\n#64=")
    )
    dx = reopen(
        doc.to_dxf(
            space=space,
            view_id=10 if space == "model" else None,
            native_annotations=True,
            font_map={"Dotum": "KOSDICED.shx", "Batang": "Malgun.ttf"},
        )
    )
    assert dx.dimstyles.get("Standard").dxf.dimtxsty.casefold() == "standard"
    expected = {"60": ("kosdiced.shx", "kosdichd.shx"), "90": ("malgun.ttf", "")}
    dims = list(dx.query("DIMENSION"))
    assert len(dims) == 2
    for dim in dims:
        name = dim.override().dimstyle_attribs["dimtxsty"]
        (source,) = dim.get_geometry_block().query("TEXT")
        assert source.dxf.style == name
        font = dx.styles.get(name).dxf
        assert (font.font.casefold(), font.bigfont.casefold()) == expected[dim.dxf.text]
        dim.render()
        (regenerated,) = dim.get_geometry_block().query("MTEXT TEXT")
        assert regenerated.dxf.style == name


def test_mixed_arrow_sizes_keep_source_graphics_without_a_common_arrow_length():
    doc = kos.loads(scene(DIMENSION.replace("#119,0.5,0.5", "#119,0.9,0.9")))
    dx = reopen(doc.to_dxf(native_annotations=True))
    (dim,) = dx.query("DIMENSION")
    assert len(dim.get_geometry_block().query("HATCH")) == 2
    assert "dimasz" not in dim.override().dimstyle_attribs
    assert dx.header.get("$DIMASZ") is None


@pytest.mark.parametrize("arrow", ["filled dot", "blanked box", "slash"])
def test_non_arrow_terminators_do_not_receive_arrow_length(arrow):
    doc = kos.loads(scene(DIMENSION.replace("filled arrow", arrow)))
    dx = reopen(doc.to_dxf(native_annotations=True))
    (dim,) = dx.query("DIMENSION")
    assert "dimasz" not in dim.override().dimstyle_attribs
    assert dx.header.get("$DIMASZ") is None


@pytest.mark.parametrize("space", ["model", "paper", "layout"])
@pytest.mark.parametrize("blocks", [False, True])
@pytest.mark.parametrize(
    "mirror,flag,angle", [("1.,0.", 4, -90), ("0.,1.", 4, 90), ("1.,1.", 0, -90)]
)
def test_mirrored_korean_font_roundtrip(space, blocks, mirror, flag, angle):
    doc = kos.loads(
        scene(
            lettering("A문", direction="0.,1.", mirror=mirror, slant=0.2),
            encoding="utf-8",
        )
    )
    result = doc.to_ir(
        space=space, preserve_blocks=blocks, font_map={"dotum.ttf": "KOSDICES.shx"}
    )
    pair = result.document["tables"]["text_styles"]["Plain"]
    assert pair == {"font": "KOSDICES.shx", "big_font": "KOSDICHS.shx"}
    dx = reopen(result.to_dxf())
    (label,) = dx.query("TEXT")
    attrs = label.dxf
    assert attrs.text == "A문" and attrs.text_generation_flag == flag
    assert attrs.rotation == pytest.approx(angle)
    assert attrs.oblique == pytest.approx(math.degrees(0.2))
    assert attrs.width == pytest.approx(0.75)
    assert (attrs.halign, attrs.valign) == (1, 2)
    assert tuple(attrs.align_point)[:2] == pytest.approx((15, 14))
    style = dx.styles.get(attrs.style).dxf
    assert (style.font, style.bigfont) == ("KOSDICES.shx", "KOSDICHS.shx")


@pytest.mark.parametrize(
    "space,blocks",
    [("model", False), ("model", True), ("layout", True), ("paper", False)],
)
@pytest.mark.parametrize("mirror,flag", [("0.,0.", 0), ("0.,1.", 4)])
def test_vertical_shx_style_is_independent_of_horizontal_and_mirror(
    space, blocks, mirror, flag
):
    body = (
        lettering("Across", mirror=mirror)
        + """
#200=TEXT_LITERAL_WITH_EXTENT('','세로',#107,'middleline centre',.DOWN.,#104,#105);
#201=ANNOTATION_TEXT_OCCURRENCE('Edges;T',(#102),#200);
"""
    )
    doc = kos.loads(scene(body, items="#201,#101", encoding="utf-8"))
    result = doc.to_ir(
        space=space, preserve_blocks=blocks, font_map={"dotum": "KOSDICHD.shx"}
    )
    dx = reopen(result.to_dxf())
    labels = {e.dxf.text: e.dxf for e in dx.query("TEXT")}
    assert labels.keys() == {"Across", "세로"}
    assert labels["Across"].style.casefold() != labels["세로"].style.casefold()
    for value, attrs in labels.items():
        style = dx.styles.get(attrs.style).dxf
        assert (style.font, style.bigfont) == ("KOSDICED.shx", "KOSDICHD.shx")
        assert bool(style.flags & 4) == (value == "세로")
        assert attrs.text_generation_flag == flag
    ttf = reopen(doc.to_dxf(space=space, preserve_blocks=blocks))
    assert all(not ttf.styles.get(e.dxf.style).dxf.flags & 4 for e in ttf.query("TEXT"))


def test_bigfont_source_and_explicit_ttf_mapping(tmp_path):
    doc = kos.loads(scene(lettering(font="KOSDICHD.shx")))
    data = doc.to_ir().document["tables"]["text_styles"]["Plain"]
    assert data == {"font": "KOSDICED.shx", "big_font": "KOSDICHD.shx"}
    target = tmp_path / "mapped.dxf"
    result = doc.write_dxf(target, font_map={"KOSDICHD.shx": "Malgun.ttf"})
    assert target.read_bytes() == result.data
    style = reopen(result).styles.get("Plain").dxf
    assert style.font.casefold() == "malgun.ttf" and not style.bigfont


def test_case_insensitive_style_collision_does_not_swap_fonts():
    body = (
        lettering("Latin")
        + """
#200=TEXT_LITERAL_WITH_EXTENT('','Second',#107,'baseline left',.RIGHT.,#204,#105);
#201=ANNOTATION_TEXT_OCCURRENCE('Edges;T',(#202),#200);
#202=PRESENTATION_STYLE_ASSIGNMENT((#203));
#203=(TEXT_STYLE('PLAIN',#109)TEXT_STYLE_WITH_BOX_CHARACTERISTICS((BOX_HEIGHT(2.))));
#204=PRE_DEFINED_TEXT_FONT('Other.ttf');
"""
    )
    doc = kos.loads(scene(body, items="#101,#201"))
    dx = reopen(doc.to_dxf())
    assert {
        e.dxf.text: dx.styles.get(e.dxf.style).dxf.font for e in dx.query("TEXT")
    } == {
        "Latin": "gulim.ttc",
        "Second": "Other.ttf",
    }


@pytest.mark.parametrize(
    ("source", "filename", "family"),
    [
        ("DoTuM.ttf", "gulim.ttc", "Dotum"),
        ("gulim.ttc", "gulim.ttc", "Dotum"),
        ("돋움체", "gulim.ttc", "DotumChe"),
        ("Gulim", "gulim.ttc", "Gulim"),
        ("궁서", "batang.ttc", "Gungsuh"),
    ],
)
def test_collection_names_survive_dxf_style_xdata(source, filename, family):
    doc = kos.loads(scene(lettering("도면", font=source), encoding="utf-8"))
    ir = doc.to_ir(preserve_blocks=False)
    assert ir.document["entities"][0]["metadata"]["kosdic"]["font"] == source
    style = reopen(ir.to_dxf()).styles.get("Plain")
    assert style.dxf.font == filename
    assert style.get_extended_font_data()[0] == family
    assert style.get_xdata("ACAD")[1].value >> 8 == 129
    original = doc.to_ir(font_map={source: "dotum.ttf"})
    assert original.document["tables"]["text_styles"]["Plain"] == {"font": "dotum.ttf"}


@pytest.mark.parametrize("space", ["model", "paper", "layout"])
@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("blocks", [False, True])
@pytest.mark.parametrize(
    ("symbol", "kind", "edges"),
    [
        ("blanked box", "LWPOLYLINE", 4),
        ("blanked arrow", "LWPOLYLINE", 3),
        ("blanked dot", "CIRCLE", 96),
    ],
)
def test_blanked_leader_masks_follow_their_own_outline(
    space, native, blocks, symbol, kind, edges
):
    doc = kos.loads(scene(LEADER.replace("open arrow", symbol)))
    assert doc.to_drawing().entities[-1].source.blanked
    out = doc.to_ir(space=space, preserve_blocks=blocks)
    dx = reopen(out.to_dxf(native_annotations=native))
    assert dx.rootdict["ACAD_WIPEOUT_VARS"].dxf.frame == 0
    (mask,) = dx.query("WIPEOUT")
    space_entities = list(mask.get_layout())
    index = space_entities.index(mask)
    if native:
        (leader,) = dx.query("LEADER")
        assert space_entities.index(leader) < index
    outline = space_entities[index + 1]
    assert outline.dxftype() == kind
    assert mask.dxf.layer == outline.dxf.layer == "Edges"
    assert mask.dxf.invisible == outline.dxf.invisible
    path = mask.boundary_path_wcs()
    assert len(path) == edges + 1 and path[0].isclose(path[-1])
    if kind == "LWPOLYLINE":
        for point, vertex in zip(path[:-1], outline.get_points("xy"), strict=True):
            assert tuple(point.xy)[:2] == pytest.approx(vertex)
    else:
        assert all(
            point.distance(outline.dxf.center) == pytest.approx(outline.dxf.radius)
            for point in path
        )


@pytest.mark.parametrize("blocks", [False, True])
def test_blanked_dimension_masks_are_owned_by_the_dimension_block(blocks):
    doc = kos.loads(
        scene(DIMENSION.replace("filled arrow", "blanked dot"), scale="1.5,1.")
    )
    dx = reopen(doc.to_dxf(preserve_blocks=blocks, native_annotations=True))
    (dim,) = dx.query("DIMENSION")
    block = dim.get_geometry_block()
    assert len(block.query("WIPEOUT")) == len(dx.query("WIPEOUT")) == 2
    for wipeout in block.query("WIPEOUT"):
        outline = block[list(block).index(wipeout) + 1]
        assert outline.dxftype() == ("CIRCLE" if blocks else "ELLIPSE")
        if not blocks:
            expected = outline.vertices(math.tau * i / 96 for i in range(96))
            assert all(
                p.isclose(q, abs_tol=1e-8)
                for p, q in zip(wipeout.boundary_path_wcs()[:-1], expected, strict=True)
            )


@pytest.mark.parametrize("symbol", ["blanked dot", "blanked box", "blanked arrow"])
def test_clipped_terminators_only_mask_inside_the_window_without_a_new_stroke(symbol):
    data = scene(LEADER.replace("open arrow", symbol)).replace(b"120.,80.", b"15.5,25.")
    doc = kos.loads(data)
    drawing = doc.to_paper()
    assert drawing.entities[-1].source.blanked
    (area,) = drawing.of_kind("fill")
    assert area.source.role == "terminator_mask"
    assert len(reopen(doc.to_dxf(space="model")).query("WIPEOUT")) == 1
    dx = reopen(doc.to_dxf(space="paper"))
    (mask,) = dx.query("WIPEOUT")
    assert not dx.query("HATCH")
    path = mask.boundary_path_wcs()
    assert max(p.x for p in path) == pytest.approx(15.5)
    assert all(p.x <= 15.5 + 1e-8 for p in path)
    edge = list(mask.get_layout())[-1]
    if symbol == "blanked dot":
        assert edge.dxftype() == "ARC"
    else:
        assert edge.dxftype() == "LWPOLYLINE" and not edge.closed


@pytest.mark.parametrize(
    ("symbol", "version"),
    [("blanked arrow", "1.1"), ("unfilled arrow", "1.2"), ("open arrow", "1.2")],
)
def test_outline_only_terminators_keep_their_original_background(symbol, version):
    data = scene(LEADER.replace("open arrow", symbol)).replace(
        b"KOSDIC : 1.2", f"KOSDIC : {version}".encode()
    )
    doc = kos.loads(data)
    assert not doc.to_drawing().entities[-1].source.blanked
    assert not reopen(doc.to_dxf(native_annotations=True)).query("WIPEOUT")


def test_opaque_interior_can_cover_the_whole_camera_without_a_visible_stroke():
    shape = DISK.replace("4.);", "0.5);").replace("(5.,5.)", "(15.,15.)")
    doc = mask(LEADER.replace("open arrow", "blanked dot"), shape=shape)
    drawing = doc.to_paper()
    assert [e.source.role for e in drawing.entities] == [
        "leader_line",
        "terminator_mask",
    ]
    assert drawing.outside_count == 1  # The text is outside.
    dx = reopen(doc.to_dxf(space="paper", native_annotations=True))
    assert [e.dxftype() for e in dx.modelspace()] == ["LEADER", "WIPEOUT"]
    for p in dx.query("WIPEOUT")[0].boundary_path_wcs():
        assert math.hypot(p.x - 15, p.y - 15) == pytest.approx(0.5, abs=0.0002)


def test_concave_camera_splits_the_mask_and_keeps_analytic_boundary_arcs():
    # Intersect a circular terminator at (15, 15) with a vertical notch.
    shape = (
        NOTCH.replace("10.", "20.")
        .replace("7.,", "15.25,")
        .replace("3.,", "14.75,")
        .replace(",3.)", ",12.)")
    )
    doc = mask(LEADER.replace("open arrow", "blanked dot"), shape=shape)
    dx = reopen(doc.to_dxf(space="paper"))
    assert [e.dxftype() for e in dx.modelspace()] == [
        "LWPOLYLINE",
        "WIPEOUT",
        "WIPEOUT",
        "ARC",
        "ARC",
    ]
    left, right = sorted(
        (m.boundary_path_wcs() for m in dx.query("WIPEOUT")),
        key=lambda ring: min(p.x for p in ring),
    )
    assert max(p.x for p in left) == pytest.approx(14.75)
    assert min(p.x for p in right) == pytest.approx(15.25)
    assert all(edge.dxf.radius == 1.25 for edge in dx.query("ARC"))
