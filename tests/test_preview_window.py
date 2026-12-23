"""A KOSCAD !DP viewing rectangle is not a replacement for the paper size."""

import math
from xml.etree import ElementTree as ET

import pytest
from kosdic_data import FILL, LINE, dib, lettering, scene

import ezkosdic as kos
from ezkosdic.__main__ import main


def sheet(body=LINE, items="#101"):
    header = f"""!Drawing_Preview_Information();
!DP('도면가로크기','60.000001','1','');
!DP('도면세로크기','30','2','');
!DP('도면미리보기','{dib().hex()}','3','');
!DP('사용자정의요소','-20,-10','4','도면뷰잉최소점');
!DP('사용자정의요소','40,20','5','도면뷰잉최대점');
!DP('사용자정의요소','3,4','6','View기준점');
!DP('사용자정의요소','0.000000','7','View회전값');
"""
    return scene(body, items, metadata=header, encoding="utf-8")


def test_preview_window_includes_reference_point_and_keeps_sheet_coordinates():
    doc = kos.loads(sheet())
    root = ET.fromstring(doc.to_svg(preview_window=True))
    assert root.get("viewBox") == "-17 56 60 30"
    assert (root.get("width"), root.get("height")) == ("2", "1")
    assert root.find("{*}g").get("transform") == "translate(0 80) scale(1 -1)"
    assert root.find("{*}rect").get("x") == "-17"
    assert root.find(".//{*}path").get("d") == "M0 0L3 4"
    assert root.find(".//{*}image") is None
    assert ET.fromstring(doc.to_svg()).get("viewBox") == "0 0 120 80"
    assert doc.to_paper().sheets[0].size == (120, 80)


def test_preview_window_needs_no_decoded_image():
    doc = kos.loads(sheet(), preview=False)
    root = ET.fromstring(doc.to_svg(preview_window=True))
    assert root.get("viewBox") == "-17 56 60 30"
    assert (root.get("width"), root.get("height")) == ("60mm", "30mm")


def symbol(label="AB", *, font="dotum.ttf", style="Plain", width=2.0):
    # 2x1 pixels for a 0.5 by 0.25 window, on a rotated label.
    text = lettering(
        label, font=font, width=width, spacing=0.3332 * width, direction="0.,1."
    )
    return (
        sheet(text.replace("'Plain'", f"'{style}'"))
        .replace(b"KOSDIC : 1.2", b"KOSDIC : 1.1")
        .replace(b"60.000001", b"0.5")
        .replace(b"'30'", b"'0.25'")
        .replace(b"-20,-10", b"-0.25,-0.125")
        .replace(b"40,20", b"0.25,0.125")
    )


@pytest.mark.parametrize("font", ["dotum.ttf", "Dotum.ttf"])
def test_preview_live_text_keeps_source_and_uses_local_pixel_offsets(font):
    raw = symbol(font=font)
    doc = kos.loads(raw)

    def label(**options):
        root = ET.fromstring(doc.to_svg(**options))
        return root.find(".//{*}text")

    ordinary = label()
    pixel = label(preview_window=True)
    assert "".join(pixel.itertext()) == "AB"
    assert pixel.get("transform").startswith(ordinary.get("transform"))
    assert "font-kerning:none" in pixel.get("style")
    if font == "Dotum.ttf":
        assert pixel.text == "AB"
        assert pixel.get("textLength") is None
        assert pixel.get("transform").endswith("translate(5.25 6.25) scale(1.08 1)")
    else:
        assert len(pixel.findall("{*}tspan")) == 2
        assert "cap-height 0.96" in pixel.get("style")
        assert pixel.get("transform").endswith("translate(3.25 5.25)")
    assert len(ordinary.findall("{*}tspan")) == 2
    mapped = label(preview_window=True, font_map={"DOTUM": "Mapped Face"})
    assert mapped.get("transform") == ordinary.get("transform")
    assert "Mapped Face" in mapped.get("font-family")
    physical = kos.loads(raw, preview=False).to_svg(preview_window=True)
    assert ET.fromstring(physical).find(".//{*}text").attrib == ordinary.attrib


@pytest.mark.parametrize(
    "style", ["LANETEXT", "GTXT", "WGTXT", "MMTXT", "STXT", "WSTXT"]
)
def test_short_drafting_labels_use_cap_height_for_pitch(style):
    doc = kos.loads(symbol("A.한", style=style, width=1.1))
    root = ET.fromstring(doc.to_svg(preview_window=True))
    label = root.find(".//{*}text")
    assert "".join(label.itertext()) == "A.한"
    spans = label.findall("{*}tspan")
    assert len(spans) == 3
    x = [float(span.get("x")) for span in spans]
    assert x == pytest.approx([v * 100 / 21 for v in [-19, -4, 15]])
    assert label.get("transform").endswith("translate(6.25 6.25)")
    original = doc.to_paper().entities[0].geometry
    assert original.width_factor == pytest.approx(0.55)
    assert original.style_name == style
    assert "<tspan" not in doc.to_svg()
    assert "<tspan" not in doc.to_svg(preview_window=True, font_map={"*": "Mapped"})


def test_free_text_and_other_styles_keep_the_regular_cells():
    for raw in (
        symbol("한글", style="Other"),
        symbol("한글", style="GTXT", font="Dotum.ttf"),
        symbol("한글" * 4, style="GTXT"),
    ):
        assert "<tspan" not in kos.loads(raw).to_svg(preview_window=True)


@pytest.mark.parametrize("size", [b"0.,4.", b"3.,0.", b"-1.E20,-1.E20"])
def test_preview_window_is_independent_of_nonpositive_paper(size, tmp_path):
    # The shared camera supplies a zero-direction view origin.
    data = (
        sheet()
        .replace(b"120.,80.", size)
        .replace(
            b"#13=CAMERA_USAGE(#3,#10);",
            b"""#13=CAMERA_USAGE(#53,#10);
#52=DIRECTION('',(0.,0.));
#53=AXIS2_PLACEMENT_2D('',#1,#52);""",
        )
    )
    doc = kos.loads(data)
    with pytest.raises(ValueError, match="positive sheet size"):
        doc.to_svg()
    with pytest.raises(ValueError, match="positive sheet size"):
        doc.to_svg(viewer_size=(800, 600))
    source, target = tmp_path / "symbol.stp", tmp_path / "symbol.svg"
    source.write_bytes(data)
    assert main(["svg", str(source), "--preview-window", "-o", str(target)]) == 0
    root = ET.fromstring(target.read_text())
    assert root.get("viewBox") == "-17 -24 60 30"
    assert root.find("{*}g").get("transform") == "translate(0 0) scale(1 -1)"
    assert root.find(".//{*}path").get("d") == "M0 0L3 4"
    assert min(doc.to_paper().sheets[0].size) <= 0


def test_preview_window_applies_camera_translation_once():
    data = sheet().replace(
        b"#14=MAPPED_ITEM('',#13,#3);",
        b"""#14=MAPPED_ITEM('',#13,#51);
#51=AXIS2_PLACEMENT_2D('',#52,#2);
#52=CARTESIAN_POINT('',(5.,8.));""",
    )
    doc = kos.loads(data)
    assert doc.to_paper().views[0].model_to_paper == (1, 0, 0, 1, 5, 8)
    assert (
        ET.fromstring(doc.to_svg(preview_window=True)).get("viewBox") == "-12 48 60 30"
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("3,4", "3,NaN"),
        ("3,4", "3,4,5"),
        ("0.000000", "0.1"),
        ("60.000001", "59.99"),
        ("40,20", "-21,20"),
        ("40,20", "inf,20"),
        ("View기준점", "Unknown"),
    ],
)
def test_bad_or_unsupported_metadata_keeps_paper_available(key, value):
    doc = kos.loads(sheet().replace(key.encode(), value.encode()))
    with pytest.raises(ValueError, match="!DP"):
        doc.to_svg(preview_window=True)
    assert 'width="120mm"' in doc.to_svg()


def test_preview_window_is_an_explicit_choice(tmp_path):
    with pytest.raises(ValueError, match="!DP"):
        kos.loads(scene(LINE)).to_svg(preview_window=True)
    source, target = tmp_path / "drawing.stp", tmp_path / "header.svg"
    source.write_bytes(sheet())
    doc = kos.readfile(source)
    with pytest.raises(ValueError, match="either"):
        doc.to_svg(viewer_size=(200, 150), preview_window=True)
    assert main(["svg", str(source), "--preview-window", "-o", str(target)]) == 0
    assert target.read_text() == doc.to_svg(preview_window=True)


def retraced_pair():
    body = (
        FILL.replace("(#102,#103)", "(#102)").replace(
            "(#1,#111,#112,#113,#1)", "(#1,#112,#1,#111,#1)"
        )
        + """
#120=ANNOTATION_FILL_AREA('',(#122));
#121=(ANNOTATION_FILL_AREA_OCCURRENCE($)REPRESENTATION_ITEM('Edges')STYLED_ITEM((#104),#120));
#122=POLYLINE('',(#113,#1,#113,#112,#113));
"""
    )
    return sheet(body, "#101,#121").replace(b"KOSDIC : 1.2", b"KOSDIC : 1.1")


def test_retraced_rectangle_is_only_recovered_in_preview():
    doc = kos.loads(retraced_pair())
    root = ET.fromstring(doc.to_svg(preview_window=True))
    repaired = root.findall(".//{*}path[@data-preview-repair='retraced-triangle']")
    assert [e.get("d") for e in repaired] == ["M0 0L4 4L4 0Z", "M0 4L0 0L4 4Z"]
    assert "data-preview-repair" not in doc.to_svg()
    assert "data-preview-repair" not in doc.to_svg(viewer_size=(120, 80))
    assert "M0 0L4 4L0 0L4 0L0 0Z" in doc.to_svg()
    assert all(
        len(e.geometry.loops[0][0].geometry.points) == 5
        for e in doc.to_paper(clip=False).of_kind("fill")
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"KOSDIC : 1.1", b"KOSDIC : 1.2"),
        (b"#101,#121", b"#101"),
        (b"#113,#112,#113", b"#113,#111,#113"),
        (b"(0.,4.)", b"(1.,4.)"),
        (b"#1,#112,#1,#111,#1", b"#1,#112,#111,#111,#1"),
    ],
)
def test_unconfirmed_retraced_shapes_are_preserved(old, new):
    data = retraced_pair()
    assert old in data
    doc = kos.loads(data.replace(old, new))
    assert "data-preview-repair" not in doc.to_svg(preview_window=True)


def preview_pen(body, *pairs):
    refs = ",".join(f"#{i}" for i in range(60, 60 + len(pairs)))
    font = f"#31=CURVE_STYLE_FONT('pattern',({refs}));" + "".join(
        f"\n#{i}=CURVE_STYLE_FONT_PATTERN({dash},{gap});"
        for i, (dash, gap) in enumerate(pairs, 60)
    )
    return kos.loads(
        sheet(body)
        .replace(b"#31=PRE_DEFINED_CURVE_FONT('continuous');", font.encode())
        .replace(b"MEASURE(0.25)", b"MEASURE(0.)")
    )


def preview_edge(doc):
    return ET.fromstring(doc.to_svg(preview_window=True)).find(
        ".//{*}path[@data-entity]"
    )


def test_short_closed_dot_pattern_marks_every_vertex_in_the_thumbnail():
    body = """
#100=POLYLINE('',(#1,#102,#103,#104,#1));
#101=STYLED_ITEM('Edges',(#35),#100);
#102=CARTESIAN_POINT('',(12.,0.));
#103=CARTESIAN_POINT('',(12.,12.));
#104=CARTESIAN_POINT('',(0.,12.));
"""
    doc = preview_pen(body, (1e-10, 20.0))
    edge = preview_edge(doc)
    assert edge.get("d").count("h0") == 4
    assert edge.get("stroke-linecap") == "round"
    assert edge.get("stroke-dasharray") is None
    assert 'stroke-dasharray="1e-10 20"' in doc.to_svg()
    for other in (
        preview_pen(body.replace("#104,#1", "#104"), (1e-10, 20.0)),
        preview_pen(body, (1e-10, 10.0)),
    ):
        assert preview_edge(other).get("stroke-dasharray") is not None


@pytest.mark.parametrize(("sweep", "first"), [(0.5, None), (2.6, 3.0)])
def test_thumbnail_centres_dots_on_arcs_and_draws_subperiod_arcs(sweep, first):
    data = f"""
#100=TRIMMED_CURVE('',#103,(PARAMETER_VALUE(0.)),(PARAMETER_VALUE({sweep})),.T.,.PARAMETER.);
#101=STYLED_ITEM('Edges',(#35),#100);
#103=CIRCLE('',#3,10.);
"""
    doc = preview_pen(data, (1e-10, 10.0))
    edge = preview_edge(doc)
    assert "A10 10" in edge.get("d")
    assert 'stroke-dasharray="1e-10 10"' in doc.to_svg()
    if first is None:
        assert edge.get("stroke-dasharray") is None
    else:
        assert float(edge.get("stroke-dashoffset")) == pytest.approx(-first)
        assert edge.get("stroke-linecap") == "round"
        assert edge.get("stroke-width") == "30"


def test_thumbnail_centres_chain_and_does_not_lose_subpixel_patterns():
    chain = preview_pen(LINE.replace("3.,4.", "559.,0."), (125.0, 25.0), (25.0, 25.0))
    edge = preview_edge(chain)
    assert edge.get("stroke-dasharray") == "142 25 25 25 125 25 25 25 142 0"
    assert 'stroke-dasharray="125 25 25 25"' in chain.to_svg()
    short = preview_pen(LINE, (0.5, 0.25))
    assert preview_edge(short).get("stroke-dasharray") is None
    assert "stroke-dasharray" in short.to_svg()
    assert "stroke-dasharray" in kos.loads(short.stp_bytes, preview=False).to_svg(
        preview_window=True
    )


def test_preview_hatch_dots_are_visible_at_the_saved_resolution():
    body = FILL.replace("FILL_AREA_STYLE('',(#106))", "FILL_AREA_STYLE('Hatch',(#114))")
    body += """
#114=FILL_AREA_STYLE_HATCHING('',#32,#115,#1,#1,0.);
#115=ONE_DIRECTION_REPEAT_FACTOR('',#116);
#116=VECTOR('',#117,20.);
#117=DIRECTION('',(0.,1.));
"""
    doc = preview_pen(body, (0.001, 20.0))
    svg = ET.fromstring(doc.to_svg(preview_window=True))
    hatch = svg.find(".//{*}path[@clip-path]")
    assert hatch.get("clip-path") == "url(#hatch0)"
    assert "h30" in hatch.get("d")
    assert hatch.get("stroke-width") == "30"
    assert "<pattern" in doc.to_svg()


def compressed_symbol(label, style, *, attribute):
    raw = symbol(label, style=style, width=1.5)
    if attribute:
        raw = raw.replace(
            b"WITH_EXTENT('','", b"WITH_EXTENT('TAG;Label;T;F','"
        ).replace(b"'Edges;T'", b"'Edges;T;Attribute_text_string'")
    return kos.loads(raw)


@pytest.mark.parametrize(
    "style,label,attribute,expected",
    [
        ("SYMBTEXT", "AA", True, [-22.22, 66.66]),
        ("SYMBTEXT", "AA", False, [-33.33, 33.33]),
        ("SIGNTXT", "3.5m", True, [-88.88, 0, 88.88, 177.76]),
        ("SIGNTXT", "719", True, [-66.66, 0, 66.66]),
        ("HS", "DM", False, [-53.328, 13.332]),
        ("HS", "Dm", False, [-33.33, 33.33]),
        ("HS", "DM", True, [-33.33, 33.33]),
    ],
)
def test_compressed_preview_cell_centres(style, label, attribute, expected):
    doc = compressed_symbol(label, style, attribute=attribute)

    def centres(**options):
        text = ET.fromstring(doc.to_svg(**options)).find(".//{*}text")
        assert "".join(text.itertext()) == label
        assert text.get("transform").endswith("scale(0.75 1)")
        return [float(t.get("x")) for t in text.findall("{*}tspan")]

    assert centres(preview_window=True) == pytest.approx(expected)
    # The original box stays compressed on paper and with explicit font maps.
    regular = [(i + 0.5 - len(label) / 2) * 66.66 for i in range(len(label))]
    assert centres() == pytest.approx(regular)
    mapped = {"font_map": {"*": "Face"}}
    preview = ET.fromstring(doc.to_svg(preview_window=True, **mapped))
    paper = ET.fromstring(doc.to_svg(**mapped))
    assert preview.find(".//{*}text").attrib == paper.find(".//{*}text").attrib
    assert preview.find(".//{*}tspan") is None


@pytest.mark.parametrize(
    "style,label,attribute",
    [("SYMBTEXT", "A한B", False), ("SIGNTXT", "3.5한", True)],
)
def test_uncompressed_pitch_is_specific_to_symbol_attributes(style, label, attribute):
    doc = compressed_symbol(label, style, attribute=attribute)
    assert "<tspan" not in doc.to_svg(preview_window=True)


@pytest.mark.parametrize(
    "label,attribute,drafting",
    [("00", True, True), ("00", False, False), ("A0", True, False)],
)
def test_numbered_balloon_values_only(label, attribute, drafting):
    doc = compressed_symbol(label, "GENERAL", attribute=attribute)
    spans = ET.fromstring(doc.to_svg(preview_window=True)).findall(".//{*}tspan")
    width = 100 * 20 / 21 if drafting else 66.66
    assert [float(t.get("x")) for t in spans] == pytest.approx([-width / 2, width / 2])


@pytest.mark.parametrize("radius, repeats", [(20, 6), (40, 13)])
def test_thumbnail_closes_the_dash_pattern_at_the_circle_seam(radius, repeats):
    doc = preview_pen(
        f"#100=CIRCLE('',#3,{radius}.);\n#101=STYLED_ITEM('Edges',(#35),#100);",
        (14.0, 6.0),
    )
    edge = preview_edge(doc)
    dash, gap = map(float, edge.get("stroke-dasharray").split())
    assert (dash + gap) * repeats == pytest.approx(2 * math.pi * radius)
    assert dash / gap == pytest.approx(14 / 6)
    assert edge.get("stroke-dashoffset") is None
    assert 'stroke-dasharray="14 6"' in doc.to_svg()
    assert 'stroke-dasharray="14 6"' in kos.loads(doc.stp_bytes, preview=False).to_svg(
        preview_window=True
    )


@pytest.mark.parametrize("sweep,sense", [(2.6, ".T."), (-2.6, ".F.")])
def test_thumbnail_open_arc_centres_its_end_dashes(sweep, sense):
    body = f"""
#100=TRIMMED_CURVE('',#103,(PARAMETER_VALUE(0.)),(PARAMETER_VALUE({sweep})),{sense},.PARAMETER.);
#101=STYLED_ITEM('Edges',(#35),#100);
#103=CIRCLE('',#3,10.);
"""
    doc = preview_pen(body, (12.0, 8.0))
    edge = preview_edge(doc)
    assert edge.get("stroke-dasharray") == "12 8"
    assert float(edge.get("stroke-dashoffset")) == pytest.approx(3)
    assert "stroke-dashoffset" not in doc.to_svg()


@pytest.mark.parametrize(
    "style,label,attr,step,anchor",
    [
        ("TXT-T", "AB", False, 66.66, 1 / 0.75),
        ("TXT-T", "AB", True, 66.66, 1.0),
        ("SIGNTXT", "도로12m", True, 88.88, 0.75),
        ("HS", "HVAC", False, 66.66, 1.375),
    ],
)
def test_legacy_labels_separate_advance_and_alignment(style, label, attr, step, anchor):
    doc = compressed_symbol(label, style, attribute=attr)
    el = ET.fromstring(doc.to_svg(preview_window=True)).find(".//{*}text")
    assert "".join(el.itertext()) == label
    columns = [1 if c.isascii() else 2 for c in label]
    left = -sum(columns) * anchor / 2
    for span, n in zip(el.findall("{*}tspan"), columns, strict=True):
        assert float(span.get("x")) == pytest.approx((left + n / 2) * step)
        left += n
    assert next(doc.to_drawing().of_kind("text")).geometry.width_factor == 0.75


def test_compact_fields_measure_the_tag_and_leave_table_numbers_alone():
    def spans(value, extent, tag="CODE", style="WGTXT"):
        raw = (
            symbol(value, width=2, style=style)
            .replace(b"WITH_EXTENT('','", f"WITH_EXTENT('{tag};Value;T;F','".encode())
            .replace(b"'Edges;T'", b"'Edges;T;Attribute_text_string'")
        )
        raw = raw.replace(b"EXTENT('',8.0,", f"EXTENT('',{extent},".encode())
        root = ET.fromstring(kos.loads(raw).to_svg(preview_window=True))
        return [float(t.get("x")) for t in root.findall(".//{*}tspan")]

    assert spans("IA0", 5.333) == pytest.approx([-83.325, -33.33, 33.33])
    assert spans("IA0", 7.0) == pytest.approx([u * 100 / 21 for u in (-20, -5, 15)])
    assert spans("0.0", 5.333) == pytest.approx([u * 100 / 21 for u in (-15, 0, 15)])
    assert spans("00", 7.0, style="WMTXT") == pytest.approx([-1000 / 21, 1000 / 21])
    assert spans("BM 0", 5.333, tag="BM번호") == pytest.approx(
        [u * 100 / 21 for u in (-30, -9, 10.5, 30)]
    )


@pytest.mark.parametrize(
    "app,version,full",
    [
        ("AutoCAD", "R15(2002)", True),
        ("AutoCAD", "R16(2004,2006)", False),
        ("Other", "R15(2002)", False),
    ],
)
def test_compressed_place_names_follow_the_drawing_index(app, version, full):
    d = compressed_symbol("가나다", "SIGNTXT", attribute=True)
    index = f"""!Drawing_Index_Information();
!DI('도면작성소프트웨어명','{app}','1','');
!DI('도면작성소프트웨어버전','{version}','1','');
""".encode()
    doc = kos.loads(d.stp_bytes.replace(b"ENDSEC;", index + b"ENDSEC;", 1))
    text = ET.fromstring(doc.to_svg(preview_window=True)).find(".//{*}text")
    spans = text.findall("{*}tspan")
    if full:
        assert [float(t.get("x")) for t in spans] == pytest.approx(
            [-111.1, 66.66, 244.42]
        )
    else:
        assert not spans
        assert text.text == "가나다"
    assert doc.to_svg() == d.to_svg()


def test_fixed_pitch_letter_uses_its_cell_even_when_extent_is_narrow():
    def live(letter, **kwargs):
        data = symbol(letter).replace(b"EXTENT('',8.0,", b"EXTENT('',1.2,")
        return ET.fromstring(kos.loads(data).to_svg(**kwargs)).find(".//{*}text")

    label = live("M", preview_window=True)
    assert label.text == "M"
    assert label.get("textLength") == "69.993"
    assert live("M").get("textLength") is None
    assert live("I", preview_window=True).get("textLength") is None
    assert (
        live("M", preview_window=True, font_map={"*": "Face"}).get("textLength") is None
    )


@pytest.mark.parametrize("sign", ["+", "±"])
def test_survey_level_attribute_measures_value_including_math_sign(sign):
    value = f"WL ({sign}) 0.00"
    raw = (
        symbol(value, font="Dotum.ttf", style="WGTXT")
        .replace(b"WITH_EXTENT('','", b"WITH_EXTENT('LEVEL;Value;T;F','")
        .replace(b"'Edges;T'", b"'Edges;T;Attribute_text_string'")
    )
    doc = kos.loads(raw)
    root = ET.fromstring(doc.to_svg(preview_window=True))
    live = root.find(".//{*}text")
    assert live.text == value
    assert float(live.get("textLength")) == pytest.approx(69.993 * len(value))
    assert live.get("lengthAdjust") == "spacingAndGlyphs"
    assert live.get("letter-spacing") is None
    assert next(doc.to_paper().of_kind("text")).geometry.attribute.tag == "LEVEL"
    original = ET.fromstring(doc.to_svg()).find(".//{*}text")
    assert original.get("textLength") != live.get("textLength")


@pytest.mark.parametrize("side,anchor", [("left", 0.0), ("right", 1.0)])
@pytest.mark.parametrize(
    "version,offset", [("R15(2002)", True), ("R16(2004,2006)", False)]
)
def test_survey_syllables_use_the_local_baseline(side, anchor, version, offset):
    raw = (
        symbol("토지", style="WGTXT")
        .replace(b"middleline centre", f"baseline {side}".encode())
        .replace(b"WITH_EXTENT('','", b"WITH_EXTENT('NAME;Value;T;F','")
        .replace(b"'Edges;T'", b"'Edges;T;Attribute_text_string'")
    )
    info = f"""!Drawing_Index_Information();
!DI('도면작성소프트웨어명','AutoCAD','1','');
!DI('도면작성소프트웨어버전','{version}','2','');
""".encode()
    doc = kos.loads(raw.replace(b"ENDSEC;", info + b"ENDSEC;", 1))
    svg = ET.fromstring(doc.to_svg(preview_window=True))
    node = svg.find(".//{*}text")
    assert node.get("transform").startswith("matrix(")
    assert "".join(node.itertext()) == "토지"
    first = -anchor * 8 / 3 + ((anchor - 0.5) / 2 if offset else 0)
    assert [float(t.get("x")) for t in node] == pytest.approx(
        [100 * (first + 2 / 3), 100 * (first + 2)]
    )
    assert ("cap-height 0.92" if offset else "cap-height 0.98") in node.get("style")
    assert doc.to_svg() == kos.loads(raw).to_svg()


@pytest.mark.parametrize("spaces", [2, 4])
def test_empty_symbol_field_retains_spaces_and_narrow_delimiters(spaces):
    value = "(" + " " * spaces + ")"
    doc = compressed_symbol(value, "SYMBTEXT", attribute=True)

    def field(**options):
        text = ET.fromstring(doc.to_svg(**options)).find(".//{*}text")
        assert "".join(text.itertext()) == value
        return text

    label = field(preview_window=True)
    assert len(label) == len(value)
    assert label.get("y") == "37"
    assert label.get("style").endswith("font-size-adjust:cap-height 0.88")
    assert all(e.get("textLength") is None for e in list(label)[1:-1])
    pitch = 66.66 / 0.75
    assert [float(e.get("textLength")) for e in (label[0], label[-1])] == pytest.approx(
        [0.6 * pitch] * 2
    )
    assert float(label.get("textLength")) == pytest.approx((0.5 * spaces + 1.2) * pitch)
    assert field().get("y") == "50"
    assert (
        field(preview_window=True, font_map={"*": "Mapped"}).attrib
        == field(font_map={"*": "Mapped"}).attrib
    )


def test_symbol_t_uses_a_narrow_advance_only_in_the_preview_field():
    doc = compressed_symbol("t", "SYMBTEXT", attribute=True)
    label = ET.fromstring(doc.to_svg(preview_window=True)).find(".//{*}text")
    assert label.text == "t"
    assert float(label.get("textLength")) == pytest.approx(0.5 * 0.75 * 66.66)
    assert float(
        ET.fromstring(doc.to_svg()).find(".//{*}text").get("textLength")
    ) == pytest.approx(1.05 * 0.75 * 66.66)
    other = compressed_symbol("t", "OTHER", attribute=True)
    assert float(
        ET.fromstring(other.to_svg(preview_window=True))
        .find(".//{*}text")
        .get("textLength")
    ) == pytest.approx(1.05 * 0.75 * 66.66)


@pytest.mark.parametrize(
    ("value", "version", "distance"),
    [
        ("12A", "R15(2002)", 88.88),
        ("123", "R15(2002)", 66.66),
        ("12A", "R16(2004,2006)", 66.66),
    ],
)
def test_r15_exit_codes_have_full_pitch_but_numeric_routes_keep_compression(
    value, version, distance
):
    d = compressed_symbol(value, "SIGNTXT", attribute=True)
    index = f"""!Drawing_Index_Information();
!DI('도면작성소프트웨어명','AutoCAD','1','');
!DI('도면작성소프트웨어버전','{version}','1','');
""".encode()
    doc = kos.loads(d.stp_bytes.replace(b"ENDSEC;", index + b"ENDSEC;", 1))
    spans = ET.fromstring(doc.to_svg(preview_window=True)).findall(".//{*}tspan")
    assert "".join(s.text for s in spans) == value
    assert float(spans[1].get("x")) - float(spans[0].get("x")) == pytest.approx(
        distance
    )
    assert doc.to_svg() == d.to_svg()


def test_mixed_sign_caption_and_separate_distance_unit_use_the_symbol_grid():
    body = symbol("m앞부터", style="SIGNTXT")
    doc = kos.loads(body)
    label = ET.fromstring(doc.to_svg(preview_window=True)).find(".//{*}text")
    assert [s.text for s in label] == list("m앞부터")
    x = [float(s.get("x")) for s in label]
    assert x[1] - x[0] == pytest.approx(99.99)
    assert x[2] - x[1] == pytest.approx(133.32)
    assert "<tspan" not in doc.to_svg()
    unit = kos.loads(symbol("m", style="SIGNTXT", width=1.8))
    label = ET.fromstring(unit.to_svg(preview_window=True)).find(".//{*}text")
    assert float(label.get("textLength")) == pytest.approx(1.05 * 0.9 * 66.66)
    for align, expected in (("baseline right", 88.88), ("middleline centre", 66.66)):
        ref = compressed_symbol("500", "SIGNTXT", attribute=True)
        doc = kos.loads(ref.stp_bytes.replace(b"middleline centre", align.encode()))
        spans = ET.fromstring(doc.to_svg(preview_window=True)).findall(".//{*}tspan")
        assert float(spans[1].get("x")) - float(spans[0].get("x")) == pytest.approx(
            expected
        )


def test_romanized_sign_uses_a_short_x_height_fallback_unless_mapped():
    doc = kos.loads(symbol("Seoul", style="SIGNTXT"))
    svg = doc.to_svg(preview_window=True)
    label = ET.fromstring(svg).find(".//{*}text")
    assert "".join(label.itertext()) == "Seoul"
    assert label.get("font-family").startswith("Lato, Dotum, ")
    assert "Lato" not in doc.to_svg()
    assert "Lato" not in doc.to_svg(preview_window=True, font_map={"*": "Mapped"})
