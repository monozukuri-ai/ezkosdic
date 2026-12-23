"""Minimal original glyphs for the two optional KOSDIC font containers."""

import json
import struct
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from kosdic_data import lettering, scene

import ezkosdic as kos
from ezkosdic.__main__ import main

pytest.importorskip("ezdxf")

LATIN = b"AutoCAD-86 shapes 1.0\r\n\x1a"
KOREAN = b"AutoCAD-86 bigfont 1.0\r\n\x1a"
HEADER = b"Test\0\x64\x14\x02\0"
# A chevron of height/width 100, with a pen-up move to the next origin at 120.
MARK = bytes([0, 8, 50, 100, 8, 50, 156, 2, 8, 20, 0, 0])
# The same chevron with a vertical origin and a 1.25-cap downward advance.
# Push the pen, offset only in stacked mode, draw, then pop and move down.
STACKED = (
    bytes([0, 5, 2, 14, 8, 206, 156, 1]) + MARK[1:-1] + bytes([14, 6, 14, 8, 0, 131, 0])
)
SPACE = bytes([0, 2, 8, 50, 0, 0])
BOW = bytes([0, 12, 0, 100, 127, 2, 8, 120, 156, 0])
HREF = "{http://www.w3.org/1999/xlink}href"


def latin(path, mark=MARK, *, extra=None):
    glyphs = {0: HEADER, 32: SPACE, 65: mark, 66: BOW, **(extra or {})}
    prefix = LATIN + struct.pack("<HHH", 0, max(glyphs), len(glyphs))
    table = b"".join(struct.pack("<HH", i, len(g)) for i, g in glyphs.items())
    path.write_bytes(prefix + table + b"".join(glyphs.values()) + b"EOF")
    return path


def korean(path, code=None, *, delta=0, mark=MARK):
    code = code if code is not None else int.from_bytes("한".encode("cp949"), "big")
    # Include a range and a vacant index slot. Offsets are absolute.
    prefix = KOREAN + struct.pack("<5H", 8, 3, 1, 0x81, 0xFE)
    start = len(prefix) + 24
    path.write_bytes(
        prefix
        + struct.pack("<HHI", 0, len(HEADER), start)
        + bytes(8)
        + struct.pack("<HHI", code, len(mark), start + len(HEADER) + delta)
        + HEADER
        + mark
    )
    return path


def sample(value, **options):
    return kos.loads(scene(lettering(value, **options), encoding="utf-8"))


def test_cjk_shapes_and_spaces_share_one_positioned_run(tmp_path):
    paths = [korean(tmp_path / "cjk.shx"), latin(tmp_path / "latin.shx")]
    doc = sample("A 한A", extent=43.0, spacing=0.7)
    svg = doc.to_svg(shx_fonts=paths)
    root = ET.fromstring(svg)
    assert root.find(".//{*}text") is None
    paths_by_id = {p.get("id"): p.get("d") for p in root.findall("{*}defs/{*}path")}
    assert paths_by_id == {"glyph-41": "M0 0L0.5 1L1 0", "glyph-D55C": "M0 0L0.5 1L1 0"}
    node = root.find(".//{*}g[@role='img']")
    assert node.attrib["aria-label"] == node.find("{*}title").text == "A 한A"
    assert node.get("transform") == "matrix(1 0 0 -1 15 14) scale(1.5 -2)"
    placements = [(n.get(HREF), n.get("transform")) for n in node.findall("{*}use")]
    # Centre on the last drawn edge, without an extra final advance.
    assert placements == [
        ("#glyph-41", "translate(-1.95 -0.5)"),
        ("#glyph-D55C", "translate(-0.25 -0.5)"),
        ("#glyph-41", "translate(0.95 -0.5)"),
    ]
    assert "vector-effect:non-scaling-stroke" in svg
    assert str(tmp_path) not in svg
    assert doc.to_svg(shx_fonts=paths[::-1]) == svg
    assert doc.to_drawing().entities[0].geometry.extent == (43.0, 2.0)
    out = tmp_path / "test.svg"
    doc.write_svg(out, shx_fonts=paths)
    assert out.read_text(encoding="utf-8") == svg


def test_curve_interior_extremum_is_used_for_the_right_anchor(tmp_path):
    doc = sample("B", align="topline right")
    svg = doc.to_svg(shx_fonts=[latin(tmp_path / "abc.shx")])
    root = ET.fromstring(svg)
    assert "C" in root.find("{*}defs/{*}path").get("d")
    p = root.find(".//{*}use").get("transform")
    x, y = map(float, p.removeprefix("translate(").removesuffix(")").split())
    assert (x, y) == pytest.approx((-0.5, -1))


@pytest.mark.parametrize(
    "align, first, last",
    [
        ("topline left", "0.5 0", "0.5 -1.25"),
        ("middleline centre", "0 1.125", "0 -0.125"),
        ("baseline right", "-0.5 2.25", "-0.5 1"),
    ],
)
def test_vertical_shx_uses_stacked_glyphs_and_own_advances(
    tmp_path, align, first, last
):
    body = lettering("A한", align=align, path="DOWN")
    body += """
#200=TEXT_LITERAL_WITH_EXTENT('','A',#107,'baseline left',.RIGHT.,#104,#105);
#201=ANNOTATION_TEXT_OCCURRENCE('Edges;T',(#102),#200);
"""
    doc = kos.loads(scene(body, items="#201,#101", encoding="utf-8"))
    fonts = [
        latin(tmp_path / "latin.shx", STACKED),
        korean(tmp_path / "ko.shx", mark=STACKED),
    ]
    root = ET.fromstring(doc.to_svg(shx_fonts=fonts))
    paths = {p.get("id"): p.get("d") for p in root.findall("{*}defs/{*}path")}
    assert paths == {
        "glyph-41": "M0 0L0.5 1L1 0",
        "glyph-41-v": "M-0.5 -1L0 0L0.5 -1",
        "glyph-D55C-v": "M-0.5 -1L0 0L0.5 -1",
    }
    node = root.find(".//{*}g[@aria-label='A한']")
    assert [(n.get(HREF), n.get("transform")) for n in node.findall("{*}use")] == [
        ("#glyph-41-v", f"translate({first})"),
        ("#glyph-D55C-v", f"translate({last})"),
    ]


@pytest.mark.parametrize("path, suffix", [("UP", "-v"), ("LEFT", "")])
def test_reverse_shx_stays_upright_and_preserves_logical_label(tmp_path, path, suffix):
    doc = sample("A한", path=path)
    fonts = [
        latin(tmp_path / "a.shx", STACKED),
        korean(tmp_path / "k.shx", mark=STACKED),
    ]
    root = ET.fromstring(doc.to_svg(shx_fonts=fonts))
    node = root.find(".//{*}g[@role='img']")
    assert node.get("aria-label") == node.findtext("{*}title") == "A한"
    assert [n.get(HREF) for n in node.findall("{*}use")] == [
        f"#glyph-D55C{suffix}",
        f"#glyph-41{suffix}",
    ]


def test_vertical_shx_requires_downward_advance_for_whole_run(tmp_path):
    body = lettering("A한", path="DOWN")
    doc = kos.loads(scene(body, encoding="utf-8"))
    paths = [latin(tmp_path / "latin.shx", STACKED), korean(tmp_path / "ko.shx")]
    root = ET.fromstring(doc.to_svg(shx_fonts=paths))
    assert root.find(".//{*}use") is None
    text = root.find(".//{*}text")
    assert text.get("writing-mode") == "vertical-rl"
    assert text.get("style") == "text-orientation:upright"
    assert text.text == "A한"


def test_shx_only_uses_explicit_files_and_falls_back_per_label(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    english = latin(tmp_path / "KOSDICES.shx")
    native = sample("A", font=english.name)
    assert ET.fromstring(native.to_svg()).find(".//{*}text").text == "A"
    assert native.to_svg(shx_fonts=english) == native.to_svg(shx_fonts=[english])
    assert native.to_svg(shx_fonts=english, viewer_text=True) == native.to_svg(
        shx_fonts=english
    )
    assert "glyph-41" in native.to_svg(shx_fonts=str(english))
    override = native.to_svg(shx_fonts=[english], font_map={"*": "My Sans"})
    assert (
        ET.fromstring(override)
        .find(".//{*}text")
        .get("font-family")
        .startswith("My Sans,")
    )
    for missing in ["A한", "A文", "A😀", "AZ"]:
        doc = sample(missing)
        root = ET.fromstring(doc.to_svg(shx_fonts=[english]))
        assert root.find(".//{*}text").text == missing
        assert root.find(".//{*}use") is None and root.find("{*}defs/{*}path") is None
        viewer = ET.fromstring(doc.to_svg(shx_fonts=[english], viewer_text=True))
        assert viewer.find(".//{*}text").get("font-size") == "140"


def test_shx_cli_pair(tmp_path):
    path = tmp_path / "doc.stp"
    out = tmp_path / "sheet.svg"
    path.write_bytes(sample("A한").stp_bytes)
    args = ["svg", str(path), "-o", str(out)]
    for p in (latin(tmp_path / "a.shx"), korean(tmp_path / "h.shx")):
        args.extend(["--shx-font", str(p)])
    assert main(args) == 0
    assert len(ET.parse(out).findall(".//{*}use")) == 2


def test_corpus_script_reports_stroke_and_fallback_labels(tmp_path):
    for i, value in enumerate(["A한A", "AZ"]):
        (tmp_path / f"sheet{i}.stp").write_bytes(sample(value).stp_bytes)
    script = Path(__file__).resolve().parents[1] / "scripts" / "check_corpus.py"
    cmd = [sys.executable, str(script), str(tmp_path), "--jobs", "2"]
    for font in [latin(tmp_path / "en.shx"), korean(tmp_path / "ko.shx")]:
        cmd.extend(["--shx-font", str(font)])
    report = json.loads(subprocess.check_output(cmd))
    totals = report["totals"]
    assert totals["svg_sheets"] == 2 and not report["failures"]
    assert totals["shx_labels"] == 1 and totals["shx_glyphs"] == 3
    assert totals["shx_fallback_labels"] == 1


def test_svg_output_cannot_overwrite_an_input_font(tmp_path, capsys):
    font = latin(tmp_path / "a.shx")
    original = font.read_bytes()
    doc = sample("A")
    with pytest.raises(ValueError, match="input SHX"):
        doc.write_svg(font, shx_fonts=font)
    source = tmp_path / "text.stp"
    source.write_bytes(doc.stp_bytes)
    assert (
        main(["svg", str(source), "--shx-font", str(font), "-o", str(font), "--force"])
        == 1
    )
    assert "input SHX" in capsys.readouterr().err
    assert font.read_bytes() == original


@pytest.mark.parametrize(
    "payload",
    [b"", b"not a font", LATIN, KOREAN, KOREAN + struct.pack("<HHH", 9, 1, 0)],
)
def test_reject_malformed_shx_headers(tmp_path, payload):
    src = tmp_path / "broken.shx"
    src.write_bytes(payload)
    with pytest.raises(ValueError, match="Invalid or unsupported SHX"):
        sample("A").to_svg(shx_fonts=[src])


@pytest.mark.parametrize("delta", [-40, 1])
def test_bigfont_index_is_range_checked(tmp_path, delta):
    font = korean(tmp_path / "bad.shx", delta=delta)
    with pytest.raises(ValueError, match="BIGFONT glyph range"):
        sample("한").to_svg(shx_fonts=[font])


def test_reject_duplicate_and_nested_shapes(tmp_path):
    path = latin(tmp_path / "abc.shx")
    with pytest.raises(ValueError, match="one Latin"):
        sample("A").to_svg(shx_fonts=[path, path])
    subshape = latin(tmp_path / "loop.shx", mark=bytes([0, 7, 65, 0]))
    with pytest.raises(ValueError, match=r"Invalid SHX glyph for U\+0041"):
        sample("A").to_svg(shx_fonts=[subshape])


def test_viewer_bulge_uses_chords_for_the_path_and_anchor(tmp_path):
    doc = sample("B", align="topline right")
    path = latin(tmp_path / "test.shx")
    root = ET.fromstring(doc.to_svg(shx_fonts=path, viewer_size=(1200, 800)))
    mark = root.find("{*}defs/{*}path")
    assert mark.get("d").count("L") == 16
    assert "C" not in mark.get("d")
    assert mark.get("stroke-width") == "1"
    assert mark.get("vector-effect") == "non-scaling-stroke"
    assert root.find(".//{*}use").get("transform") == "translate(-0.5 -1)"
    paper = ET.fromstring(doc.to_svg(shx_fonts=path))
    assert "C" in paper.find("{*}defs/{*}path").get("d")


@pytest.mark.parametrize("direction", ["UP", "LEFT", "DOWN", "RIGHT"])
def test_only_down_selects_stacked_shapes_in_the_viewer(tmp_path, direction):
    doc = sample("A한", path=direction)
    fonts = [
        latin(tmp_path / "a.shx", STACKED),
        korean(tmp_path / "b.shx", mark=STACKED),
    ]
    root = ET.fromstring(doc.to_svg(viewer_size=(800, 600), shx_fonts=fonts))
    suffix = "-v" if direction == "DOWN" else ""
    assert [p.get(HREF) for p in root.findall(".//{*}use")] == [
        "#glyph-41" + suffix,
        "#glyph-D55C" + suffix,
    ]


def legacy_preview(label, *, spacing=0.6664, version=b"1.1", font="dotum.ttf"):
    from kosdic_data import LINE
    from test_preview_window import sheet

    return kos.loads(
        sheet()
        .replace(b"KOSDIC : 1.2", b"KOSDIC : " + version)
        .replace(
            LINE.encode(),
            lettering(
                label, height=2.0, width=2.0, spacing=spacing, font=font
            ).encode(),
        )
    )


def test_proportional_preview_keeps_pen_up_advances_and_font_map_precedence(tmp_path):
    font = latin(tmp_path / "latin.shx")
    doc = legacy_preview("A A", font="Dotum.ttf")
    svg = doc.to_svg(shx_fonts=font, preview_window=True)
    root = ET.fromstring(svg)
    glyphs = root.findall(".//{*}use")
    origins = [float(g.get("transform").split("(")[1].split()[0]) for g in glyphs]
    assert len(origins) == 2
    assert origins[1] - origins[0] == pytest.approx((1.2 + 0.5) * 0.98)
    assert "<use" not in doc.to_svg(
        shx_fonts=font, preview_window=True, font_map={"dotum": "Live Face"}
    )
    ordinary = legacy_preview("A A")
    assert doc.to_svg(shx_fonts=font) == ordinary.to_svg(shx_fonts=font)


def test_koscad_preview_strokes_use_full_and_half_width_cells(tmp_path):
    fonts = [latin(tmp_path / "latin.shx"), korean(tmp_path / "korean.shx")]
    doc = legacy_preview("A한A")
    root = ET.fromstring(doc.to_svg(shx_fonts=fonts, preview_window=True))
    label = root.find(".//{*}g[@role='img']")
    assert label.get("aria-label") == "A한A"
    assert label.get("shape-rendering") == "crispEdges"
    assert len(root.findall("{*}defs/{*}path")) == 2
    glyphs = label.findall("{*}use")
    assert glyphs[1].get(HREF) == "#glyph-D55C-cell"
    origins = [float(g.get("transform").split("(")[1].split()[0]) for g in glyphs]
    assert origins[1] - origins[0] == pytest.approx(0.6666)
    assert origins[2] - origins[1] == pytest.approx(1.3332)
    assert all(float(g.get("stroke-width")) > 0 for g in glyphs)
    assert "kosdic-cell" not in doc.to_svg(shx_fonts=fonts)
    assert "kosdic-cell" not in doc.to_svg(shx_fonts=fonts, viewer_size=(500, 300))
    assert "kosdic-cell" not in doc.to_svg(
        shx_fonts=fonts, preview_window=True, font_map={"Dotum": "Mapped Face"}
    )


def test_preview_strokes_preserve_standard_spacing_and_whole_missing_runs(tmp_path):
    font = latin(tmp_path / "latin.shx")
    for doc in [
        legacy_preview("AB", spacing=0.2),
        legacy_preview("AB", version=b"1.2"),
    ]:
        svg = doc.to_svg(shx_fonts=font, preview_window=True)
        assert "kosdic-cell" not in svg and "kosdic-glyph" in svg
    root = ET.fromstring(
        legacy_preview("A한").to_svg(shx_fonts=font, preview_window=True)
    )
    assert root.find(".//{*}text").text == "A한"
    assert root.find(".//{*}use") is None


def test_rotated_drafting_cells_match_live_advances(tmp_path):
    from test_preview_window import symbol

    fonts = [latin(tmp_path / "latin.shx"), korean(tmp_path / "korean.shx")]
    doc = kos.loads(symbol("A한A", style="LANETEXT", width=1.1))
    root = ET.fromstring(doc.to_svg(preview_window=True, shx_fonts=fonts))
    glyphs = root.findall(".//{*}use")
    assert len(glyphs) == 3
    x = [float(g.get("transform").split("(")[1].split()[0]) for g in glyphs]
    assert x[1] - x[0] == pytest.approx(20 / 21)
    assert x[2] - x[1] == pytest.approx(28 / 21)
    assert all(" 0.98)" in g.get("transform") for g in glyphs)
    assert "<use" not in doc.to_svg(
        preview_window=True, shx_fonts=fonts, font_map={"dotum": "Override"}
    )


@pytest.mark.parametrize("style", ["STXT", "WSTXT"])
def test_compressed_table_anchor_and_full_digit_cell_pitch(tmp_path, style):
    from test_preview_window import symbol

    # Synthetic Latin glyphs isolate the cell origins from font metrics.
    font = latin(tmp_path / "latin.shx")
    value = (
        symbol("AA", style=style, width=1.5)
        .replace(b"WITH_EXTENT('','AA'", b"WITH_EXTENT('Q;Quantity;T;F','AA'")
        .replace(b"'Edges;T'", b"'Edges;T;Attribute_text_string'")
    )
    doc = kos.loads(value)
    g = next(doc.to_paper().of_kind("text")).geometry
    assert g.attribute.tag == "Q" and g.width_factor == 0.75
    root = ET.fromstring(doc.to_svg(preview_window=True, shx_fonts=font))
    uses = root.findall(".//{*}use")
    pitch = 20 / 21
    origins = [float(u.get("transform").split("(")[1].split()[0]) for u in uses]
    assert origins == pytest.approx([0.0625 - 0.75 * pitch, 0.0625 + 0.25 * pitch])
    # Changing letter width leaves the pen round and glyph reuse intact.
    assert len(root.findall(".//{*}defs/{*}path")) == 1
    assert all("scale(0.98 0.98)" in u.get("transform") for u in uses)
    live = ET.fromstring(doc.to_svg(preview_window=True))
    spans = live.findall(".//{*}tspan")
    assert [float(p.get("x")) for p in spans] == pytest.approx(
        [-25 * pitch, 75 * pitch]
    )
    caption = kos.loads(symbol("AA=", style=style, width=1.5))
    live = ET.fromstring(caption.to_svg(preview_window=True))
    spans = live.findall(".//{*}tspan")
    assert [float(p.get("x")) for p in spans] == pytest.approx(
        [-75 * pitch, 0.0, 75 * pitch]
    )


@pytest.mark.parametrize(
    "style,attribute,pitch,anchor",
    [
        ("SYMBTEXT", True, 0.6666, 0.75),
        ("SYMBTEXT", False, 0.49995, 1.0),
        ("HS", False, 0.49995, 1.3),
    ],
)
def test_preview_shx_respects_pitch_and_anchor_independently(
    tmp_path, style, attribute, pitch, anchor
):
    from test_preview_window import compressed_symbol

    doc = compressed_symbol("AA", style, attribute=attribute)
    font = latin(tmp_path / "latin.shx")
    svg = ET.fromstring(doc.to_svg(preview_window=True, shx_fonts=font))
    uses = svg.findall(".//{*}use")
    origins = [float(u.get("transform").split("(")[1].split()[0]) for u in uses]
    first = 0.0625 - 0.03 - anchor * pitch
    assert origins == pytest.approx([first, first + pitch])
    assert all("scale(0.92 0.92)" in u.get("transform") for u in uses)


def test_mixed_symbol_attribute_keeps_full_hangul_cell(tmp_path):
    from test_preview_window import compressed_symbol

    fonts = [latin(tmp_path / "latin.shx"), korean(tmp_path / "big.shx")]
    doc = compressed_symbol("A한B", "SYMBTEXT", attribute=True)
    root = ET.fromstring(doc.to_svg(preview_window=True, shx_fonts=fonts))
    uses = root.findall(".//{*}use")
    origins = [float(u.get("transform").split("(")[1].split()[0]) for u in uses]
    pitch = 0.6666
    start = 0.0625 - 0.03 - 0.75 * 2 * pitch
    assert origins == pytest.approx([start, start + pitch, start + 3 * pitch])

    live = ET.fromstring(doc.to_svg(preview_window=True))
    spans = live.findall(".//{*}tspan")
    assert [t.text for t in spans] == ["A", "한", "B"]
    assert [float(t.get("x")) for t in spans] == pytest.approx([-88.88, 44.44, 177.76])
    latin_width, hangul, last = [float(t.get("textLength")) for t in spans]
    assert hangul == pytest.approx(2 * latin_width)
    assert last == latin_width
    assert "<tspan" not in doc.to_svg()
    assert "<tspan" not in doc.to_svg(preview_window=True, font_map={"*": "Custom"})


@pytest.mark.parametrize("options", [{}, {"viewer_size": (1246, 785)}])
def test_long_shx_run_uses_the_same_centre_across_interpreters(tmp_path, options):
    # Ten 1.2-unit advances plus a one-unit final glyph give an exact
    # 13-unit run. Incremental summation may displace its middle origin.
    font = latin(tmp_path / "latin.shx")
    root = ET.fromstring(sample("A" * 11).to_svg(shx_fonts=font, **options))
    glyphs = root.findall(".//{*}use")
    assert len(glyphs) == 11
    assert glyphs[5].get("transform") == "translate(-0.5 -0.5)"


@pytest.mark.parametrize("value", ["(A)", "t"])
def test_narrow_symbol_strokes_keep_their_cell_centres(tmp_path, value):
    from test_preview_window import symbol

    # A thin angle with a half-cap advance.
    angle = bytes([0, 8, 10, 50, 8, 246, 50, 2, 8, 50, 156, 0])
    font = latin(tmp_path / "small.shx", extra={ord(c): angle for c in "()t"})

    def origins(style, **options):
        doc = kos.loads(symbol(value, style=style))
        root = ET.fromstring(doc.to_svg(shx_fonts=font, **options))
        label = root.find(".//{*}g[@aria-label='" + value + "']")
        return [
            float(s.get("transform").split("(")[1].split()[0])
            for s in label.findall("{*}use")
        ]

    ordinary = origins("Plain", preview_window=True)
    special = origins("SYMBTEXT", preview_window=True)
    assert len(special) == len(ordinary) == len(value)
    for c, x, y in zip(value, special, ordinary):
        assert x - y == pytest.approx(0 if c == "A" else (0.6666 - 0.5 * 0.92) / 2)
    assert origins("SYMBTEXT") == origins("Plain")


def test_bigfont_subpaths_must_have_disjoint_ink_including_the_curve_interior(tmp_path):
    from ezkosdic._shx import StrokeFonts

    def get(mark, sample=True):
        font = korean(tmp_path / "segments.shx", mark=bytes(mark))
        return StrokeFonts(font, sample=sample).get("한")

    separate = [0, 8, 0, 100, 2, 8, 90, 156, 1, 8, 0, 100, 2, 8, 30, 156, 0]
    assert get(separate, False).columns is None
    assert get(separate).columns == (0, 0.9, "M0 0L0 1", "M0.9 0L0.9 1")
    # The bow's endpoints are both at x=0, but the arc reaches x=0.5
    # and crosses a stroke at x=0.4. Its pen must stay connected.
    crossing = get([0, 12, 0, 100, 127, 2, 8, 40, 156, 1, 8, 0, 100, 2, 8, 80, 156, 0])
    assert "C" in crossing.path and crossing.columns is None


@pytest.mark.parametrize("spaces,advance", [(1, 0.6666), (2, 0.5), (4, 0.5)])
def test_spaced_hangul_heading_uses_the_space_glyph_in_preview(
    tmp_path, spaces, advance
):
    from test_preview_window import symbol

    fonts = [latin(tmp_path / "latin.shx"), korean(tmp_path / "big.shx")]
    value = "한" + " " * spaces + "한"
    raw = symbol(value).replace(b"middleline centre", b"baseline left")
    doc = kos.loads(raw)
    root = ET.fromstring(doc.to_svg(preview_window=True, shx_fonts=fonts))
    label = root.find(".//{*}g[@role='img']")
    assert label.get("aria-label") == value
    a, b = [
        float(node.get("transform").split("(")[1].split()[0])
        for node in label.findall("{*}use")
    ]
    assert b - a == pytest.approx(1.3332 + spaces * advance)
    live = ET.fromstring(doc.to_svg(preview_window=True)).find(".//{*}text")
    assert "".join(live.itertext()) == value
    if spaces == 1:
        assert len(live) == 0
    else:
        assert len(live) == len(value)
        assert float(live[-1].get("x")) - float(live[0].get("x")) == pytest.approx(
            133.32 + spaces * 46
        )
    assert "<tspan" not in doc.to_svg()
    assert "<tspan" not in doc.to_svg(preview_window=True, font_map={"*": "Custom"})
