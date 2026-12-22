import io
import json
import math
from pathlib import Path
from xml.etree import ElementTree

import ezdxf
import pytest
from kosdic_data import DIMENSION, LEADER, LINE, scene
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
    dx = reopen(result.to_dxf())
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
