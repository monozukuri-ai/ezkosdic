"""Viewer display choices must not change the underlying drawing."""

from xml.etree import ElementTree as ET

import pytest
from kosdic_data import FILL, LINE, lettering, scene

import ezkosdic as kos
from ezkosdic.__main__ import main

SIZE = (1200, 800)


def screen(doc, **options):
    return ET.fromstring(doc.to_svg(viewer_size=SIZE, **options))


def test_client_area_includes_near_border_pixels_and_scales_pens():
    doc = kos.loads(scene(LINE))
    root = screen(doc)
    assert root.get("width") == "1200" and root.get("height") == "800"
    assert root.get("viewBox") == "0 0 1200 800"
    assert root.find("{*}rect").get("fill") == "black"
    assert root.find("{*}g").get("transform") == "translate(0.5 800.5) scale(10 -10)"
    assert root.find(".//{*}polygon").get("points") == (
        "-0.05 -0.05 120.05 -0.05 120.05 80.05 -0.05 80.05"
    )
    edge = root.find(".//{*}path")
    assert edge.get("stroke-width") == "0.1"
    assert edge.get("stroke") == "#00ff00"
    assert screen(doc, clip=False).find(".//{*}clipPath") is None
    paper = ET.fromstring(doc.to_svg())
    assert paper.get("width") == "120mm"
    assert paper.find("{*}rect").get("fill") == "white"
    assert paper.find(".//{*}path").get("stroke-width") == "0.25"


@pytest.mark.parametrize(
    ("size", "transform"),
    [
        ((1400, 800), "translate(100.5 800.5) scale(10 -10)"),
        ((600, 500), "translate(0.5 450.5) scale(5 -5)"),
    ],
)
def test_fit_preserves_aspect_and_centers_the_sheet(size, transform):
    doc = kos.loads(scene(LINE.replace("3.,4.", "3.04,4.06")))
    root = ET.fromstring(doc.to_svg(viewer_size=size))
    assert root.find("{*}g").get("transform") == transform
    path = root.find(".//{*}path").get("d")
    assert path == ("M0 0L3 4.1" if size[0] == 1400 else "M0 0L3 4")
    assert "3.04 4.06" in doc.to_svg()


@pytest.mark.parametrize(
    "size", [(0, 2), (100, -2), (True, 100), (3.1, 2), (2,), (2**31, 1), "3x2"]
)
def test_invalid_client_size(size):
    with pytest.raises(ValueError, match="positive pixel"):
        kos.loads(scene(LINE)).to_svg(viewer_size=size)


@pytest.mark.parametrize("path", ["LEFT", "UP", "DOWN", "RIGHT"])
def test_live_viewer_text_uses_the_same_horizontal_line_for_all_paths(path):
    doc = kos.loads(scene(lettering("AB", path=path)))
    el = screen(doc).find(".//{*}text")
    assert el.text == "AB"
    assert el.get("font-size") == "1394"
    assert "font-kerning:none" in el.get("style")
    assert el.get("writing-mode") is None
    assert el.get("direction") is None
    assert doc.to_paper().entities[0].geometry.path == path.lower()


@pytest.mark.parametrize("stem", ["KOSDICES", "KOSDICED", "kosdichs", "kosdichd"])
def test_viewer_ttf_fallback_is_proportional_even_for_stroke_presets(stem):
    doc = kos.loads(scene(lettering("AB", font=f"{stem}.SHX")))
    baseline = screen(kos.loads(scene(lettering("AB"))))

    def family(root):
        return root.find(".//{*}text").get("font-family")

    assert family(screen(doc)) == family(baseline)
    assert family(screen(doc, font_map={stem: "monospace"})) == "monospace"
    assert "monospace" in family(ET.fromstring(doc.to_svg()))


def test_viewer_uses_one_active_face_across_source_font_names():
    doc = kos.loads(scene(lettering("AGE", font="Arial.ttf")))
    label = screen(doc).find(".//{*}text")
    assert label.get("font-family").startswith("Dotum,")
    assert (
        ET.fromstring(doc.to_svg())
        .find(".//{*}text")
        .get("font-family")
        .startswith("Arial,")
    )
    assert (
        screen(doc, font_map={"Arial": "Arial"})
        .find(".//{*}text")
        .get("font-family")
        .startswith("Arial,")
    )


def test_full_sheet_allows_glyph_overhang_but_not_partial_windows():
    data = scene(lettering("AB").replace("15.,14.", "60.,0."))
    full = kos.loads(data)
    assert screen(full).find(".//{*}g[@clip-path]") is None
    assert ET.fromstring(full.to_svg()).find(".//{*}g[@clip-path]") is not None
    # Retain a smaller camera opening inside a larger paper rectangle.
    data = data.replace(
        b"#16=PRESENTATION_SIZE(#15,#4);",
        b"""#16=PRESENTATION_SIZE(#15,#51);
#51=PLANAR_BOX('',150.,100.,#3);""",
    )
    assert screen(kos.loads(data)).find(".//{*}g[@clip-path]") is not None


def attribute(values, *, constant=False, placed=True, visible=True, items="#101"):
    flags = ("T" if visible else "F") + ";" + ("T" if constant else "F")
    body = (
        lettering("default", attribute=f"CODE;Caption;{flags}")
        + """
#200=TEXT_LITERAL_WITH_EXTENT('','km',#107,'middleline centre',.RIGHT.,#104,#105);
#201=ANNOTATION_TEXT_OCCURRENCE('Edges;T',(#102),#200);
#210=TEXT_LITERAL_WITH_EXTENT('CODE;Caption;T;F','default',#107,'middleline centre',.RIGHT.,#104,#105);
#211=ANNOTATION_TEXT_OCCURRENCE('Edges;T;Attribute_text_string',(#102),#210);
"""
    )
    data = scene(body, items=items).replace(
        b"MAPPED_ITEM('',#22", f"MAPPED_ITEM('{values}',#22".encode()
    )
    if placed:
        data = data.replace(
            b"#25=STYLED_ITEM('0'", b"#25=STYLED_ITEM('0;Attribute_subfigure_locate'"
        )
    return kos.loads(data)


@pytest.mark.parametrize(
    ("values", "constant", "placed", "view", "normal"),
    [
        ("other;value", False, True, "CODE", "default"),
        ("CODE;first;CODE;last", False, True, "first", "first"),
        ("CODE;", False, True, "", ""),
        ("code;1:20", False, True, "1:20", "1:20"),
        ("CODE:1:20", False, True, "CODE", "1:20"),
        ("CODE;123", True, True, "default", "default"),
        ("CODE;123", True, False, "CODE", "default"),
        ("CODE;123", False, False, "CODE", "default"),
    ],
)
def test_viewer_tags_are_distinct_from_exchange_values(
    values, constant, placed, view, normal
):
    doc = attribute(values, constant=constant, placed=placed)
    assert (screen(doc).find(".//{*}text").text or "") == view
    assert doc.to_drawing().entities[0].geometry.text == normal
    assert (
        ET.fromstring(doc.to_svg(viewer_text=True)).find(".//{*}text").text or ""
    ) == normal


@pytest.mark.parametrize("visible", [True, False])
def test_viewer_counts_the_model_positions_of_ordinary_and_hidden_text(visible):
    doc = attribute(
        "other;skip;CODE;second;code;third;CODE;fourth",
        visible=visible,
        items="#101,#201,#211",
    )
    live = [node.text for node in screen(doc).findall(".//{*}text")]
    assert live == (["CODE"] if visible else []) + ["km", "third"]
    assert doc.to_paper().entities[-1].geometry.text == "third"


def test_hatch_strokes_fit_the_pixels_and_stay_inside_a_clip():
    body = (
        FILL.replace("FILL_AREA_STYLE('',(#106))", "FILL_AREA_STYLE('Hatch',(#114))")
        + """
#114=FILL_AREA_STYLE_HATCHING('',#32,#115,#1,#1,0.);
#115=ONE_DIRECTION_REPEAT_FACTOR('',#116);
#116=VECTOR('',#117,2.);
#117=DIRECTION('',(0.,1.));
"""
    )
    doc = kos.loads(scene(body))
    root = screen(doc)
    assert root.find(".//{*}pattern") is None
    line = root.find(".//{*}path[@clip-path]")
    assert line.get("clip-path") == "url(#hatch0)"
    # Only expand rows intersecting the four-unit fill, at y = 0, 2, 4.
    assert line.get("d").count("M") == 3
    assert (
        root.find(".//{*}clipPath[@id='hatch0']/{*}path").get("clip-rule") == "evenodd"
    )
    dense = kos.loads(scene(body.replace("#117,2.", "#117,0.00001")))
    assert screen(dense).find(".//{*}pattern") is not None


def test_viewer_cli(tmp_path, capsys):
    source = tmp_path / "source.stp"
    source.write_bytes(scene(LINE))
    target = tmp_path / "screen.svg"
    args = ["svg", str(source), "-o", str(target)]
    assert main([*args, "--viewer-size", "1200X800"]) == 0
    assert target.read_text() == kos.readfile(source).to_svg(viewer_size=SIZE)
    assert main([*args, "--force", "--viewer-size", "2x0"]) == 1
    assert "positive pixel" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main([*args, "--viewer-size", "typo"])
    assert "WIDTHxHEIGHT" in capsys.readouterr().err


def two_views(*, frame_first=True, circle=False, frozen=False, framed=True):
    body = (
        LINE
        + """
#51=PRESENTATION_VIEW('Detail',(#52),#9);
#52=CAMERA_IMAGE_2D_WITH_SCALE('',#53,#4);
#53=CAMERA_USAGE(#54,#20);
#54=CAMERA_MODEL_D2_SHAPE_CLIPPING('',#4,.T.,#55);
#55=COMPOSITE_CURVE('',(#56),.U.);
#56=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.T.,#57);
#57=CIRCLE('',#3,20.);
#58=CAMERA_USAGE(#3,#51);
#59=MAPPED_ITEM('',#58,#3);
#60=POLYLINE('',(#1,#61,#62,#63,#1));
#61=CARTESIAN_POINT('',(30.,0.));
#62=CARTESIAN_POINT('',(30.,30.));
#63=CARTESIAN_POINT('',(0.,30.));
#64=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.T.,#60);
#65=STYLED_ITEM('0',(#35),#5);
#66=STYLED_ITEM('0',(#35),#55);
"""
    )
    if not circle:
        body = body.replace(".T.,#57)", ".T.,#60)")
    sheet = b"#65,#14,#66,#59" if frame_first else b"#14,#59,#65,#66"
    if not framed:
        sheet = b"#14,#59"
    data = scene(body).replace(b"COMPOSITE_CURVE('',()", b"COMPOSITE_CURVE('',(#64)")
    data = data.replace(b"'Main',(#14)", b"'Main',(" + sheet + b")")
    if frozen:
        data = data.replace(b"LAYER_PROPERTIES(.F.,$,", b"LAYER_PROPERTIES(.F.,(#51),")
    return kos.loads(data)


@pytest.mark.parametrize(
    ("opts", "reason"),
    [
        ({"frame_first": False}, "late-frame"),
        ({"framed": False}, "missing-frame"),
        ({"circle": True}, "circle-frame"),
        ({"frozen": True}, "frozen-layer"),
    ],
)
def test_viewer_retains_hidden_groups_and_print_geometry(opts, reason):
    doc = two_views(**opts)
    root = screen(doc)
    hidden = root.findall(f".//{{*}}g[@data-viewer-hidden='{reason}']")
    assert hidden and all(g.get("display") == "none" for g in hidden)
    assert any(g.find(".//{*}path[@data-entity='100']") is not None for g in hidden)
    paper = doc.to_svg()
    assert "data-viewer-hidden" not in paper
    assert 'data-entity="100"' in paper
    if reason != "frozen-layer":
        assert "data-viewer-hidden" not in doc.to_svg(viewer_size=SIZE, clip=False)


def test_multi_view_with_preceding_frames_remains_visible():
    root = screen(two_views())
    assert len(root.findall(".//{*}path[@data-entity='100']")) == 2
    assert not root.findall(".//{*}g[@data-viewer-hidden]")


def test_plain_camera_next_to_a_framed_view_remains_visible():
    body = two_views().stp_bytes.replace(
        b"#5=COMPOSITE_CURVE('',(#64),", b"#5=COMPOSITE_CURVE('',(),"
    )
    doc = kos.loads(body.replace(b"(#65,#14,#66,#59)", b"(#14,#66,#59)"))
    assert doc.to_paper().views[0].clip_id is None
    assert not screen(doc).findall(".//{*}g[@data-viewer-hidden]")


def test_concentric_circle_fill_on_a_single_view_is_not_hidden():
    body = FILL.replace("POLYLINE('',(#1,#111,#112,#113,#1))", "CIRCLE('',#110,2.)")
    doc = kos.loads(scene(body))
    root = screen(doc)
    assert not root.findall(".//{*}g[@data-viewer-hidden]")
    assert root.find(".//{*}path[@fill-rule='evenodd']") is not None


@pytest.mark.parametrize(
    ("text", "expected"),
    [("TV", "0"), ("FM", "70"), ("한", "22.5"), ("출", "37.5"), ("기", "90")],
)
def test_live_viewer_estimates_only_the_last_bearing(text, expected):
    doc = kos.loads(scene(lettering(text), encoding="utf-8"))
    el = screen(doc).find(".//{*}text")
    assert el.get("x") == expected
    paper = ET.fromstring(doc.to_svg(viewer_text=True)).find(".//{*}text")
    assert paper.get("font-size") == "140" and paper.get("y") == "-70"
