"""Text geometry and font selection without system font dependencies."""

import math
from xml.etree import ElementTree as ET

import pytest
from kosdic_data import lettering, scene

import ezkosdic as kos


def label(doc, **kwargs):
    (node,) = ET.fromstring(doc.to_svg(**kwargs)).findall(".//{*}text")
    return node


def text(doc):
    (item,) = doc.to_drawing().of_kind("text")
    return item.geometry


def matrix(node):
    transform = node.attrib["transform"]
    assert transform.startswith("matrix(")
    return tuple(map(float, transform[7:].split(")")[0].split()))


def test_double_escaped_style_and_font_names_leave_windows_path_intact():
    body = lettering(font=r"C:\\CAD\\Fonts\\\\X2\\B3CBC6C0\\X0\\.ttf")
    doc = kos.loads(scene(body.replace("'Plain'", r"'\\X2\\AD6DD1A0CCAD\\X0\\'")))
    assert text(doc).style_name == "국토청"
    assert text(doc).font == "C:\\CAD\\Fonts\\돋움.ttf"
    assert label(doc).get("font-family").startswith("Dotum, 돋움,")
    assert "C:" not in doc.to_svg()


@pytest.mark.parametrize(
    ("source", "prefix"),
    [
        ("GuLim.TTC", "Dotum, 돋움, Gulim, 굴림,"),
        ("Gulim.ttf", "Gulim, 굴림,"),
        ("malgun.ttf", "Malgun Gothic, 맑은 고딕,"),
        ("KOSDICHS.shx", "DotumChe, 돋움체, Noto Sans Mono CJK KR,"),
        ("MyFace.otf", "MyFace, Dotum, 돋움,"),
    ],
)
def test_css_font_aliases_preserve_the_declared_font(source, prefix):
    doc = kos.loads(scene(lettering(font=source)))
    family = label(doc).attrib["font-family"]
    assert family.startswith(prefix)
    assert "CJK KR" in family
    assert text(doc).font == source


@pytest.mark.parametrize(
    ("source", "name", "fallback", "generic"),
    [
        ("DotumChe", "DotumChe", "Noto Sans Mono CJK KR", "monospace"),
        ("굴림체", "GulimChe", "Noto Sans Mono CJK KR", "monospace"),
        ("Batang.ttc", "Batang", "Noto Serif CJK KR", "serif"),
        ("궁서", "Gungsuh", "Noto Serif CJK KR", "serif"),
    ],
)
def test_korean_faces_have_compatible_fallbacks(source, name, fallback, generic):
    doc = kos.loads(scene(lettering(font=source), encoding="utf-8"))
    faces = label(doc).get("font-family").split(", ")
    assert faces[0] == name and fallback in faces and faces[-1] == generic
    assert len(faces) == len(set(faces))


def test_font_map_priority_and_file_names(tmp_path):
    doc = kos.loads(scene(lettering(font=r"C:\\Fonts\\DOTUM.ttf")))
    fonts = {"*": "Other", "dotum": "First", "dotum.TTF": "M PLUS 1p"}
    assert label(doc, font_map=fonts).get("font-family").startswith("'M PLUS 1p',")
    assert (
        label(doc, font_map={"Dotum": "My Font"})
        .get("font-family")
        .startswith("My Font,")
    )
    assert label(doc, font_map={"*": "Any"}).get("font-family").startswith("Any,")
    dest = tmp_path / "text.svg"
    doc.write_svg(dest, font_map=fonts)
    assert dest.read_text(encoding="utf-8") == doc.to_svg(font_map=fonts)
    assert "M PLUS" not in doc.to_svg()
    ir = doc.to_ir(validate=False, font_map={"dotum": "New.ttf"}).document
    assert ir["tables"]["text_styles"] == {"Plain": {"font": "New.ttf"}}
    assert doc.to_ir(validate=False).document["tables"]["text_styles"] == {
        "Plain": {"font": "gulim.ttc", "family": "Dotum"}
    }


@pytest.mark.parametrize(
    "value", ["", "a/b.ttf", r"..\x.ttf", "a, b", "url(x)", "a\nb"]
)
def test_font_map_rejects_paths_and_css(value):
    doc = kos.loads(scene(lettering()))
    with pytest.raises(ValueError, match="font mapping"):
        doc.to_svg(font_map={"*": value})
    with pytest.raises(ValueError, match="font mapping"):
        doc.to_ir(validate=False, font_map={"*": value})


@pytest.mark.parametrize(
    ("vert", "y"), [("baseline", None), ("middleline", "50"), ("topline", "100")]
)
@pytest.mark.parametrize(
    ("horiz", "anchor"), [("left", "start"), ("centre", "middle"), ("right", "end")]
)
def test_korean_and_latin_share_cap_coordinates_and_no_trailing_gap(
    vert, y, horiz, anchor
):
    data = scene(
        lettering("A문1", align=f" {vert}  {horiz}  ", spacing=0.25),
        encoding="utf-8",
    )
    doc = kos.loads(data)
    n = label(doc)
    assert n.text == "A문" and n.get("letter-spacing") == "12.5"
    assert n[0].text == "1" and n[0].get("letter-spacing") == "0"
    assert n.get("text-anchor") == anchor and n.get("y") == y
    assert n.get("dominant-baseline") == "alphabetic"
    assert float(n.get("textLength")) == 400
    assert n.get("style") == "font-size-adjust:cap-height 1"
    assert n.get("text-rendering") == "geometricPrecision"
    assert "dx" not in n.attrib


@pytest.mark.parametrize("value", ["a\u0301b", "A\U00020000"])
def test_no_individual_offsets_inside_combining_and_supplementary_characters(value):
    doc = kos.loads(scene(lettering(value, spacing=0.5), encoding="utf-8"))
    node = label(doc)
    assert node.text == value
    assert node.get("letter-spacing") == "25" and "dx" not in node.attrib


@pytest.mark.parametrize("path", ["DOWN", "UP"])
@pytest.mark.parametrize(
    "align,x,ys",
    [
        ("topline left", "50", [50, 175, 300]),
        ("middleline centre", "0", [-125, 0, 125]),
        ("baseline right", "-50", [-300, -175, -50]),
    ],
)
def test_vertical_centres_follow_path_and_scaled_spacing(path, align, x, ys):
    body = lettering("A도1", path=path, align=align, spacing=0.5)
    doc = kos.loads(scene(body, scale="2.,3.", encoding="utf-8"))
    assert text(doc).spacing == 1.5
    node = label(doc)
    assert node.text == "A도1"
    assert node.get("writing-mode") == "vertical-rl"
    assert node.get("style") == "text-orientation:upright"
    assert node.get("transform").endswith(" scale(0.03 0.06)")
    assert node.get("x") == x
    expected = ys[::-1] if path == "UP" else ys
    assert list(map(float, node.get("y").split())) == expected
    assert "textLength" not in node.attrib


def test_vertical_overall_height_controls_the_column_not_the_width():
    body = lettering("123", path="DOWN").replace(
        "PLANAR_EXTENT('',8.0,2.0)", "PLANAR_EXTENT('',1.5,10.)"
    )
    assert label(kos.loads(scene(body))).get("y") == "-200 0 200"


@pytest.mark.parametrize("value", ["a\u0301b", "A\U00020000"])
def test_vertical_complex_glyphs_stay_in_one_run_without_a_horizontal_advance(value):
    doc = kos.loads(scene(lettering(value, path="DOWN"), encoding="utf-8"))
    node = label(doc)
    assert node.text == value and node.get("writing-mode") == "vertical-rl"
    assert "y" not in node.attrib and "textLength" not in node.attrib


@pytest.mark.parametrize("path", ["DOWN", "UP"])
def test_vertical_clip_without_extent_uses_column_height(path):
    body = lettering("ABC", path=path, spacing=0.5)
    body = body.replace("_WITH_EXTENT", "").replace(",#105);", ");")
    data = scene(body)
    edge = kos.loads(data.replace(b"120.,80.", b"22.,11.")).to_paper()
    assert len(edge.entities) == 1 and edge.diagnostics[0].code == "partial-text-clip"
    outside = kos.loads(data.replace(b"120.,80.", b"13.,17.")).to_paper()
    assert not outside.entities and outside.outside_count == 1


def test_leftward_text_keeps_logical_order_and_left_alignment():
    doc = kos.loads(scene(lettering("AB", path="LEFT", align="topline left")))
    node = label(doc)
    assert node.text == "AB"
    assert (
        node.get("direction") == "rtl" and node.get("unicode-bidi") == "bidi-override"
    )
    assert node.get("text-anchor") == "end" and node.get("y") == "100"


@pytest.mark.parametrize(
    "align,value,x,y",
    [
        ("topline left", "FT7", "0", "0"),
        ("middleline centre", "도면", "6", "-70"),
        ("baseline right", "FT7", "7", "-120"),
        ("middleline right", "A1층", "12", "-70"),
    ],
)
def test_viewer_text_anchors_on_font_metrics_without_stretching(align, value, x, y):
    def make(extent, gap):
        record = lettering(value, align=align, extent=extent, spacing=gap)
        return kos.loads(scene(record, encoding="utf-8"))

    a = make(5.0, 0.0)
    b = make(28.0, 1.5)
    assert a.to_svg() != b.to_svg()
    assert a.to_svg(viewer_text=True) == b.to_svg(viewer_text=True)
    node = label(b, viewer_text=True, font_map={"*": "My Sans"})
    assert node.get("font-family").startswith("My Sans,")
    assert node.text == value
    assert node.get("font-size") == "140"
    assert node.get("dominant-baseline") == "text-before-edge"
    assert (node.get("x"), node.get("y")) == (x, y)
    assert node.get("transform").endswith(" scale(0.015 0.02)")
    assert "textLength" not in node.attrib and "letter-spacing" not in node.attrib
    assert text(b).extent == (28.0, 2.0)


@pytest.mark.parametrize("mirror,sign", [("0.,0.", 1), ("0.,1.", -1)])
def test_viewer_text_slant_precedes_character_width_and_insertion(mirror, sign):
    body = lettering("AB", slant=0.25, width=1.6, mirror=mirror)
    doc = kos.loads(scene(body, scale="1.5,0.75"))
    actual = matrix(label(doc, viewer_text=True))
    assert actual[2] == pytest.approx(-sign * 1.6 * math.tan(0.25))
    assert matrix(label(doc))[2] == pytest.approx(-2 * math.tan(0.25))


def test_viewer_text_only_applies_to_rightward_single_lines(tmp_path):
    for path in ["UP", "LEFT", "DOWN"]:
        doc = kos.loads(scene(lettering("AB", path=path)))
        assert doc.to_svg(viewer_text=True) == doc.to_svg()
    doc = kos.loads(scene(lettering("AB")))
    target = tmp_path / "viewer.svg"
    doc.write_svg(target, viewer_text=True)
    assert target.read_text(encoding="utf-8") == doc.to_svg(viewer_text=True)


@pytest.mark.parametrize(
    ("mx", "my", "mirrored", "basis"),
    [
        (0, 0, False, (0, 1, 1, 0)),
        (1, 0, True, (0, -1, 1, 0)),
        (0, 1, True, (0, 1, -1, 0)),
        (1, 1, False, (0, -1, -1, 0)),
    ],
)
def test_mirror_flags_in_the_placement_frame(mx, my, mirrored, basis):
    data = scene(lettering(mirror=f"{mx}.,{my}.", direction="0.,1.", angle=0.7))
    doc = kos.loads(data)
    g = text(doc)
    assert g.mirror_direction == (mx, my)
    assert g.mirrored is mirrored
    assert g.rotation == pytest.approx(-math.pi / 2 if mx else math.pi / 2)
    assert g.box_rotation == 0.7
    assert matrix(label(doc)) == pytest.approx((*basis, 15, 14))
    row = doc.to_ir(validate=False, preserve_blocks=False).document["entities"][0]
    assert row["metadata"]["kosdic"]["mirror_direction"] == [mx, my]
    assert row["metadata"]["kosdic"]["box_rotation"] == 0.7


@pytest.mark.parametrize("flip", ["0.,0.", "0.,1.", "1.,1."])
@pytest.mark.parametrize("sx,sy", [(2.0, 1.0), (3.0, -2.0)])
def test_nonuniform_scale_preserves_rotated_slanted_glyph_basis(flip, sx, sy):
    doc = kos.loads(
        scene(
            lettering(
                direction="3.,4.", mirror=flip, slant=0.2, angle=0.9, spacing=0.5
            ),
            scale=f"{sx},{sy}",
        )
    )
    g = text(doc)
    mx, my = [1 - 2 * float(x) for x in flip.split(",")]
    # Transform the two source vectors directly, without decomposing them.
    bx, by = mx * 0.6 * sx, mx * 0.8 * sy
    ux = -my * 0.8 * sx + math.tan(0.2) * bx
    uy = my * 0.6 * sy + math.tan(0.2) * by
    a, b, c, d, x, y = matrix(label(doc))
    advance = g.height * g.width_factor
    assert (x, y) == pytest.approx((15 * sx, 14 * sy))
    assert (a * advance, b * advance) == pytest.approx((1.5 * bx, 1.5 * by))
    assert (-c * g.height, -d * g.height) == pytest.approx((2 * ux, 2 * uy))
    assert g.height == pytest.approx(2 * abs(sx * sy) / math.hypot(bx, by))
    assert g.spacing == pytest.approx(0.5 * math.hypot(bx, by))
    assert g.box_slant == 0.2


def test_clipping_follows_the_mirrored_baseline():
    def paper(flags):
        body = lettering(mirror=flags, align="baseline left").replace(
            "(15.,14.)", "(-6.,14.)"
        )
        return kos.loads(scene(body)).to_paper()

    assert len(paper("0.,0.").entities) == 1
    assert not paper("1.,0.").entities


def legacy(body):
    return kos.loads(
        scene(body, encoding="utf-8").replace(b"KOSDIC : 1.2", b"KOSDIC : 1.1")
    )


@pytest.mark.parametrize(
    ("side", "first"), [("left", 0.5), ("centre", -1.0), ("right", -2.5)]
)
def test_dotum_symbol_pitch_uses_value_and_avoids_trailing_tracking(side, first):
    doc = legacy(
        lettering(
            "MIF",
            spacing=0.4998,
            extent=43.5,
            attribute="LABEL_TITLE;part;T;F",
            align="middleline " + side,
        )
    )
    node = label(doc)
    assert node.get("text-anchor") == "middle"
    assert not {"dx", "letter-spacing"}.intersection(node.attrib)
    assert "".join(node.itertext()) == "MIF"
    step = (1.5 + 0.4998) / 2
    assert float(node.get("textLength")) * 0.02 * 0.75 == pytest.approx(2.5 * step)
    assert [float(s.get("x")) * 0.02 * 0.75 for s in node] == pytest.approx(
        [(first + i) * step for i in range(3)]
    )
    assert node[0].get("textLength") and "textLength" not in node[1].attrib
    assert text(doc).extent == (43.5, 2)
    forced = label(doc, font_map={"dotum": "monospace"})
    assert forced.get("font-family") == "monospace"
    assert forced.text == "MIF" and "font-weight" not in forced.attrib
    assert float(forced.get("textLength")) * 0.02 == pytest.approx(3 * step)


@pytest.mark.parametrize("letter", ["M", "a", "3", "I"])
def test_single_symbol_attribute_matches_one_cell_of_a_longer_value(letter):
    def symbol(value):
        return label(
            legacy(
                lettering(
                    value, spacing=0.4998, extent=43.5, attribute="LABEL_TITLE;part;T;F"
                )
            )
        )

    single, pair = symbol(letter), symbol(letter + "X")
    assert single.text == letter
    if letter == "I":
        assert single.get("textLength") is pair[0].get("textLength") is None
        assert single.get("transform").endswith("scale(0.75 1)")
    else:
        assert float(single.get("textLength")) == pytest.approx(
            0.75 * float(pair[0].get("textLength"))
        )


def test_full_and_half_width_cells_and_ideographic_spaces():
    doc = legacy(lettering("문A　B", spacing=0.4998))
    node = label(doc)
    assert node.text == "문A　B"
    assert node.get("font-size") == "100"
    assert float(node.get("textLength")) * 0.02 == pytest.approx(3 * (1.5 + 0.4998))
    assert "dx" not in node.attrib


@pytest.mark.parametrize(
    ("is_legacy", "name", "gap"),
    [
        (False, "Dotum.ttf", 0.4998),
        (True, "Other.ttf", 0.4998),
        (True, "Dotum.ttf", 0.5),
    ],
)
def test_explicit_extent_wins_outside_koscad_symbol_convention(is_legacy, name, gap):
    body = lettering("AA", spacing=gap, font=name)
    doc = legacy(body) if is_legacy else kos.loads(scene(body))
    n = label(doc)
    assert "".join(n.itertext()) == "AA" and float(n.get("textLength")) * 0.02 == 8
    assert n.get("letter-spacing") == f"{gap / 0.02:g}"
    assert n[0].get("letter-spacing") == "0"


def attribute_doc(values, *, constant=False, marked=True):
    flag = "T" if constant else "F"
    body = lettering("base", attribute=f"CODE;Caption;T;{flag}")
    data = scene(body).replace(
        b"MAPPED_ITEM('',#22", f"MAPPED_ITEM('{values}',#22".encode()
    )
    if marked:
        data = data.replace(
            b"#25=STYLED_ITEM('0'", b"#25=STYLED_ITEM('0;Attribute_subfigure_locate'"
        )
    return kos.loads(data)


@pytest.mark.parametrize(
    ("values", "want"),
    [
        ("unused;skip;code;23", "23"),
        ("CODE;A;code;B", "A"),
        ("CODE;1:20", "1:20"),
        ("CODE;", ""),
        (" CODE : A ; X:B;", "A"),
        ("CODE:2:3", "2:3"),
        (r"CODE;\\X2\\C11C\\X0\\", "서"),
        ("UNKNOWN;X", "base"),
        ("CODE;x;missing", "base"),
    ],
)
def test_subfigure_values_are_resolved_before_layout(values, want):
    doc = attribute_doc(values)
    g = text(doc)
    assert g.text == want
    assert g.literal == ("base" if want != "base" else None)
    assert doc.entity(100).records[0].parameters[1] == "base"
    assert "".join(label(doc).itertext()) == want
    ir = doc.to_ir(validate=False, preserve_blocks=False)
    if want:
        (row,) = ir.document["entities"]
        assert row["text"] == want
        assert row["metadata"]["kosdic"].get("literal") == g.literal
    else:
        assert ir.statistics.skipped == 1 and not ir.document["entities"]


def test_constant_and_unmarked_attributes_keep_the_literal():
    assert text(attribute_doc("CODE;X", constant=True)).text == "base"
    assert text(attribute_doc("CODE;X", marked=False)).text == "base"


def test_repeated_insertions_keep_their_own_text_in_blocks_and_on_paper():
    body = (
        lettering("base", attribute="CODE;Caption;T;F")
        + """
#201=MAPPED_ITEM('CODE;One',#22,#23);
#202=STYLED_ITEM('0;Attribute_subfigure_locate',(#35),#201);
#203=MAPPED_ITEM('CODE;Two',#22,#204);
#204=SYMBOL_TARGET('',#107,1.,1.);
#205=STYLED_ITEM('0;Attribute_subfigure_locate',(#35),#203);
"""
    )
    doc = kos.loads(scene(body, root="#202,#205,#25"))
    assert [
        (e.geometry.text, e.geometry.insert) for e in doc.to_paper().of_kind("text")
    ] == [
        ("One", (15, 14)),
        ("Two", (30, 28)),
        ("base", (15, 14)),
    ]
    assert [x.text for x in ET.fromstring(doc.to_svg()).findall(".//{*}text")] == [
        "One",
        "Two",
        "base",
    ]
    data = doc.to_ir(validate=False).document
    blocks = data["tables"]["blocks"]
    assert [blocks[e["block"]]["entities"][0]["text"] for e in data["entities"]] == [
        "One",
        "Two",
        "base",
    ]


@pytest.mark.parametrize(
    ("flag", "first"), [("T;F", ["1"]), ("T;T", ["base"]), ("F;F", [])]
)
def test_duplicate_tags_pair_by_occurrence_even_with_other_text_in_between(flag, first):
    body = (
        lettering("base", attribute=f"ROUTE;No;{flag}")
        + """
#200=TEXT_LITERAL_WITH_EXTENT('','km',#107,'middleline centre',.RIGHT.,#104,#105);
#201=ANNOTATION_TEXT_OCCURRENCE('Edges;T',(#102),#200);
#210=TEXT_LITERAL_WITH_EXTENT('ROUTE;No;T;F','base',#107,'middleline centre',.RIGHT.,#104,#105);
#211=ANNOTATION_TEXT_OCCURRENCE('Edges;T;Attribute_text_string',(#102),#210);
"""
    )
    data = scene(body, items="#201,#101,#201,#211")
    data = data.replace(
        b"#25=STYLED_ITEM('0'", b"#25=STYLED_ITEM('0;Attribute_subfigure_locate'"
    )

    def values(names, include_hidden=False):
        doc = kos.loads(
            data.replace(b"MAPPED_ITEM('',#22", f"MAPPED_ITEM('{names}',#22".encode())
        )
        return [
            e.geometry.text
            for e in doc.to_paper(include_hidden=include_hidden).of_kind("text")
        ]

    assert values("ROUTE;1;ROUTE;50") == ["km", *first, "km", "50"]
    assert values("ROUTE:1;ROUTE:50", True)[-1] == "50"
    assert values("ROUTE;7")[-1] == "7"


@pytest.mark.parametrize(
    ("style", "characteristics", "expected"),
    [
        (
            "BOX_CHARACTERISTICS",
            "(BOX_HEIGHT(3.),BOX_WIDTH(2.))",
            (3, 2 / 3, None, False),
        ),
        ("SPACING", "LENGTH_MEASURE(0.5)", (2, 1, 0.5, False)),
        ("MIRROR", "#111", (2, 1, None, True)),
    ],
)
def test_single_style_subtype_preserves_name_and_appearance(
    style, characteristics, expected
):
    body = lettering(mirror="0.,1.")
    old = next(s for s in body.splitlines() if s.startswith("#103="))
    simple = rf"#103=TEXT_STYLE_WITH_{style}('\\X2\\AD6DD1A0CCAD\\X0\\',#109,{characteristics});"
    doc = kos.loads(scene(body.replace(old, simple)))
    (placed,) = doc.to_drawing().of_kind("text")
    g = placed.geometry
    assert (g.height, g.width_factor, g.spacing, g.mirrored) == expected
    assert g.style_name == "국토청" and placed.style.color == "red"


def multi_text(*, members="#100,#201", **options):
    body = lettering("First").replace("(#102),#100);", "(#102),#200);")
    body += f"""
#200=COMPOSITE_TEXT_WITH_EXTENT('Note',({members}),#205);
#201=(COMPOSITE_TEXT((#202,#203))COMPOSITE_TEXT_WITH_EXTENT(#205)GEOMETRIC_REPRESENTATION_ITEM()REPRESENTATION_ITEM('Lower'));
#202=TEXT_LITERAL_WITH_EXTENT('','도면',#206,'middleline right',.RIGHT.,#204,#208);
#203=TEXT_LITERAL('','R',#207,'baseline left',.RIGHT.,#104);
#204=PRE_DEFINED_TEXT_FONT('Batang');
#205=PLANAR_EXTENT('',34.,12.);
#206=AXIS2_PLACEMENT_2D('',#209,#2);
#207=AXIS2_PLACEMENT_2D('',#210,#211);
#208=PLANAR_EXTENT('',5.,2.);
#209=CARTESIAN_POINT('',(19.,9.));
#210=CARTESIAN_POINT('',(26.,9.));
#211=DIRECTION('',(0.,1.));
"""
    return kos.loads(scene(body, encoding="utf-8", **options))


def test_composite_text_respects_each_line_placement_font_and_source():
    doc = multi_text(scale="2.,1.")
    paper = doc.to_paper()
    assert not paper.diagnostics
    parts = list(paper.of_kind("text"))
    assert [(e.source.item_id, e.source.target_id, e.entity_id) for e in parts] == [
        (101, 200, 100),
        (101, 200, 202),
        (101, 200, 203),
    ]
    assert len({e.source.order for e in parts}) == 3
    assert all(e.layer == "Edges" and e.style.color == "red" for e in parts)
    t = [e.geometry for e in parts]
    assert [(g.text, g.insert) for g in t] == [
        ("First", (30, 14)),
        ("도면", (38, 9)),
        ("R", (52, 9)),
    ]
    assert [g.extent for g in t] == [(16, 2), (10, 2), None]
    assert t[2].rotation == pytest.approx(math.pi / 2)
    root = ET.fromstring(doc.to_svg(font_map={"Batang": "Local KR"}))
    lines = root.findall(".//{*}text")
    assert [n.text for n in lines] == ["First", "도면", "R"]
    assert lines[1].get("font-family").startswith("Local KR,")
    assert lines[1].get("text-anchor") == "end"
    assert [matrix(n)[4:] for n in lines] == [g.insert for g in t]
    ir = doc.to_ir(validate=False)
    (block,) = ir.document["tables"]["blocks"].values()
    assert [row["text"] for row in block["entities"]] == ["First", "도면", "R"]
    assert block["entities"][1]["insert"] == [19, 9]


def test_composite_text_hidden_members_and_reused_sublists():
    doc = multi_text(members="#201,#100,#201", hidden="#202")
    assert [e.geometry.text for e in doc.to_paper().entities] == ["R", "First", "R"]
    full = doc.to_paper(include_hidden=True)
    assert [e.source.visible for e in full.entities] == [False, True, True, False, True]
    assert not full.diagnostics


def test_bad_composite_members_do_not_drop_the_other_lines():
    doc = multi_text(members="#200,#100,#105,#201")
    paper = doc.to_paper()
    assert [e.geometry.text for e in paper.entities] == ["First", "도면", "R"]
    assert [(i.entity_id, i.code) for i in paper.diagnostics] == [
        (200, "cyclic-reference"),
        (105, "invalid-geometry"),
    ]


@pytest.mark.parametrize("space", ["model", "paper", "layout"])
def test_composite_text_dxf_reopens_as_independently_placed_text(tmp_path, space):
    pytest.importorskip("cad2d_ir")
    ezdxf = pytest.importorskip("ezdxf")
    path = tmp_path / "labels.dxf"
    result = multi_text().write_dxf(path, space=space, preserve_blocks=False)
    assert result.statistics.skipped == 0
    dx = ezdxf.readfile(path)
    first, second, last = dx.modelspace().query("TEXT")
    assert [t.dxf.text for t in [first, second, last]] == ["First", "도면", "R"]
    assert tuple(second.dxf.align_point) == (19, 9, 0)
    assert dx.styles.get(second.dxf.style).get_extended_font_data()[0] == "Batang"
    assert last.dxf.rotation == pytest.approx(90)
    assert not dx.audit().errors
