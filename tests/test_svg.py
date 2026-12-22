"""Check sheet graphics independently of the optional DXF writer."""

import math
from xml.etree import ElementTree

import pytest
from kosdic_data import FILL, LINE, scene

import ezkosdic as kos


def paths(doc, entity=100):
    return ElementTree.fromstring(doc.to_svg()).findall(
        f".//{{*}}path[@data-entity='{entity}']"
    )


def test_zero_weight_solid_is_a_hairline_even_on_a_very_wide_page():
    data = (
        scene(LINE)
        .replace(b"120.,80.", b"12000.,8.")
        .replace(b"MEASURE(0.25)", b"MEASURE(0.)")
    )
    doc = kos.loads(data)
    (path,) = paths(doc)
    assert path.get("stroke-width") == "1"
    assert path.get("vector-effect") == "non-scaling-stroke"
    assert doc.to_paper().entities[0].style.line_width == 0


@pytest.mark.parametrize(("layer", "expected"), [(True, 0.25), (False, 0.001)])
def test_nested_symbol_scale_applies_only_to_explicit_strokes(layer, expected):
    data = scene(
        LINE
        + """
        #50=DRAUGHTING_MODEL('Wrapper',(#25),#9);
        #51=REPRESENTATION_MAP(#4,#50);
        #52=SYMBOL_TARGET('',#3,-2.,2.);
        #53=MAPPED_ITEM('',#51,#52);
        #54=STYLED_ITEM('0',(#35),#53);
        """,
        root="#54",
        scale="-0.001,0.001",
    )
    if not layer:
        data = data.replace(
            b"#35=PRESENTATION_STYLE_ASSIGNMENT((#34,#36))",
            b"#35=PRESENTATION_STYLE_ASSIGNMENT((#34))",
        )
    doc = kos.loads(data)
    (path,) = paths(doc)
    assert path.get("d") == "M0 0L0.006 0.008"
    assert not path.get("vector-effect")
    assert float(path.get("stroke-width")) == pytest.approx(expected)
    assert doc.to_paper().entities[0].style.line_width == (0.25 if layer else 0.5)


def dashed(data, stroke=0.5, gap=0.25):
    font = f"""#31=CURVE_STYLE_FONT('DASHED',(#51));
    #51=CURVE_STYLE_FONT_PATTERN({stroke},{gap});"""
    return kos.loads(
        data.replace(
            b"#31=PRE_DEFINED_CURVE_FONT('continuous');", font.encode()
        ).replace(b"MEASURE(0.25)", b"MEASURE(0.)")
    )


def test_centered_dashes_follow_each_side_of_a_closed_polyline():
    doc = dashed(
        scene("""
       #100=POLYLINE('',(#1,#102,#103,#104,#1));
       #101=STYLED_ITEM('Edges',(#35),#100);
       #102=CARTESIAN_POINT('',(1.,0.));
       #103=CARTESIAN_POINT('',(1.,1.));
       #104=CARTESIAN_POINT('',(0.,1.));
       """)
    )
    edges = paths(doc)
    assert len(edges) == 4
    for e in edges:
        assert e.get("stroke-dasharray") == "0.5 0.25"
        assert e.get("stroke-dashoffset") == "0.125"
        assert e.get("vector-effect") is None
    assert len(doc.to_paper().entities) == 1


@pytest.mark.parametrize(
    ("length", "pattern", "offset"),
    [
        (0.5, None, None),
        (0.75, "0.5 0.25", "0.25"),
        (1.375, "0.5625 0.25", None),
        (2.125, "0.5 0.25", "0.3125"),
        (1e7, "0.5 0.25", "0.125"),
    ],
)
def test_dashes_do_not_expand_to_a_path_per_stroke(length, pattern, offset):
    doc = dashed(scene(LINE.replace("3.,4.", f"{length},0.")))
    (edge,) = paths(doc)
    assert edge.get("stroke-dasharray") == pattern
    assert edge.get("stroke-dashoffset") == offset


def test_dot_pattern_uses_round_caps_and_preserves_period():
    doc = dashed(scene(LINE.replace("3.,4.", "1.125,0.")), 1e-10, 0.25)
    endpoints, edge = paths(doc)
    assert endpoints.get("d") == "M0 0h0M1.125 0h0"
    assert endpoints.get("stroke-linecap") == "round"
    assert endpoints.get("stroke-dasharray") is None
    first = float(edge.get("d").split(" ")[0][1:])
    assert first == pytest.approx(0.3125)
    assert edge.get("stroke-linecap") == "round"
    assert list(map(float, edge.get("stroke-dasharray").split())) == [1e-10, 0.25]
    assert edge.get("stroke-dashoffset") is None


def test_very_short_dotted_line_retains_its_original_path():
    doc = dashed(scene(LINE.replace("3.,4.", "0.01,0.")), 1e-10, 0.25)
    (edge,) = paths(doc)
    assert edge.get("d") == "M0 0L0.01 0"
    assert edge.get("stroke-linecap") == "round"


def test_screen_hairline_preserves_the_specified_pen_width_for_print():
    doc = kos.loads(scene(LINE).replace(b"MEASURE(0.25)", b"MEASURE(0.0001)"))
    (edge,) = paths(doc)
    assert edge.get("stroke-width") == "0.0001"
    root = ElementTree.fromstring(doc.to_svg())
    rules = root.find(".//{*}style").text
    assert (
        "@media screen and (max-width:150000px),screen and (max-height:100000px)"
        in rules
    )
    assert 'stroke-width="0.0001"' in rules
    assert not edge.get("vector-effect")


def test_hatch_keeps_its_physical_pitch_and_pen_width():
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
    pattern = ElementTree.fromstring(doc.to_svg()).find(".//{*}pattern")
    assert math.isclose(float(pattern.get("height")), 2)
    assert pattern.get("patternTransform") == "matrix(1 0 0 1 0 -1)"
    stroke = pattern.find("{*}path")
    assert stroke.get("stroke-width") == "0.25"
    assert stroke.get("d") == "M0 1H2"


@pytest.mark.parametrize(("w", "h"), [("1.E-17", "0.003"), ("0.003", "1.E-17")])
def test_nearly_one_dimensional_hairline_normalizes_only_svg_coordinates(w, h):
    raw = (
        scene(LINE.replace("3.,4.", f"{w},{h}"), root="#101")
        .replace(b"120.,80.", f"{w},{h}".encode())
        .replace(b"MEASURE(0.25)", b"MEASURE(0.)")
    )
    d = kos.loads(raw)
    root = ElementTree.fromstring(d.to_svg())
    size = (float(w), float(h))
    assert d.to_paper().sheets[0].size == size
    assert all(
        math.isclose(float(root.get(attr)[:-2]), v, rel_tol=1e-12)
        for attr, v in zip(["width", "height"], size)
    )
    box = tuple(map(float, root.attrib["viewBox"].split()[2:]))
    assert min(box) == 1.0 and math.isclose(max(box), max(size) / min(size))
    assert root.find("{*}g").get("transform").startswith("scale(1e+17) ")
    assert root.find(".//{*}clipPath") is None
    assert paths(d)[0].get("vector-effect") == "non-scaling-stroke"
    assert "@media screen" in root.find(".//{*}style").text
    # A line crossing the frame still needs a mask.
    outside = kos.loads(raw.replace(f"({w},{h})".encode(), b"(3.,4.)"))
    assert ElementTree.fromstring(outside.to_svg()).find(".//{*}clipPath") is not None


def test_small_symbol_fits_the_screen_but_preserves_its_ordinary_viewbox():
    raw = scene(LINE).replace(b"120.,80.", b"0.125,0.25")
    root = ElementTree.fromstring(kos.loads(raw).to_svg())
    assert root.get("width") == "0.125mm" and root.get("height") == "0.25mm"
    assert root.get("viewBox") == "0 0 0.125 0.25"
    assert root.find(".//{*}clipPath") is not None
    assert "svg:root{width:100%;height:100%}" in root.find(".//{*}style").text


@pytest.mark.parametrize("curve", ["CIRCLE('',#3,4.)", "ELLIPSE('',#3,4.,2.)"])
@pytest.mark.parametrize("direction", [1, -1])
def test_tiny_arc_and_near_full_turn_use_distinct_svg_commands(curve, direction):
    def render_sweep(angle):
        data = scene(f"""
        #100={curve};
        #101=STYLED_ITEM('Edges',(#35),#102);
        #102=TRIMMED_CURVE('',#100,(PARAMETER_VALUE(2.5)),(PARAMETER_VALUE({2.5 + direction * angle})),
            .{"T" if direction > 0 else "F"}.,.PARAMETER.);
        """)
        doc = kos.loads(data)
        (path,) = paths(doc, entity=102)
        return path.attrib["d"]

    small = render_sweep(2e-12)
    assert small.count("L") == 1 and "A" not in small
    a, b = small[1:].split("L")
    assert a != b
    assert render_sweep(0.25).count("A") == 1
    assert render_sweep(math.tau - 2e-9).count("A") == 2


def test_small_dashes_on_sheet_hairlines_retain_round_caps():
    data = scene(LINE.replace("3.,4.", "300.,400.")).replace(
        b"120.,80.", b"12000.,11000."
    )
    endpoints, edge = paths(dashed(data, 0.5, 1.0))
    assert endpoints.get("stroke-linecap") == "round"
    assert float(edge.get("stroke-width")) > 10
    assert edge.get("stroke-dasharray") == "0.5 1"
    assert edge.get("stroke-linecap") == "round"
