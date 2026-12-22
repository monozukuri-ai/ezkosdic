"""Tiny authored outlines exercise the viewer without machine-specific fonts."""

from xml.etree import ElementTree as ET

import pytest
from kosdic_data import lettering, scene

import ezkosdic as kos
from ezkosdic.__main__ import main

pytest.importorskip("fontTools")

SIZE = (720, 480)


def face(width, *, cubic=False):
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.t2CharStringPen import T2CharStringPen
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    font = FontBuilder(1000, isTTF=not cubic)
    names = [".notdef", "space", "A"]
    font.setupGlyphOrder(names)
    font.setupCharacterMap({32: "space", 65: "A"})
    glyphs = {}
    for name in names:
        pen = T2CharStringPen(width, None) if cubic else TTGlyphPen(None)
        if name == "A":
            pen.moveTo((0, 0))
            if cubic:
                pen.curveTo((0, 600), (400, 600), (400, 0))
            else:
                pen.qCurveTo((200, 700), (400, 0))
            pen.closePath()
        glyphs[name] = pen.getCharString() if cubic else pen.glyph()
    if cubic:
        font.setupCFF("Local", {"FullName": "Local"}, glyphs, {})
    else:
        font.setupGlyf(glyphs)
    font.setupHorizontalMetrics(
        {key: (width if key != "space" else 250, 0) for key in names}
    )
    font.setupHorizontalHeader(ascent=900, descent=-100)
    font.setupNameTable({"familyName": "Local", "styleName": f"Test{width}"})
    font.setupOS2()
    font.setupPost()
    return font.font


def sample(value="AA", **options):
    return kos.loads(scene(lettering(value, **options), encoding="utf-8"))


def placed(root):
    return [
        tuple(map(float, item.get("transform")[10:-1].split()))
        for item in root.findall(".//{*}use")
    ]


def test_reuses_outlines_and_aligns_on_last_ink(tmp_path):
    path = tmp_path / "type.ttf"
    face(600).save(path)
    doc = sample("A A", align="topline right")
    svg = doc.to_svg(viewer_size=SIZE, viewer_font=path)
    root = ET.fromstring(svg)
    assert str(tmp_path) not in svg
    assert root.find(".//{*}text") is None
    assert root.find(".//{*}g[@aria-label='A A']/{*}title").text == "A A"
    (glyph,) = root.findall("{*}defs/{*}path")
    assert glyph.get("id") == "outline-41"
    assert glyph.get("d") == "M0 0Q200 700 400 0Z"
    assert placed(root) == [(-1250, -900), (-400, -900)]
    assert doc.to_drawing().entities[0].geometry.text == "A A"
    assert "<use" not in doc.to_svg()


def test_cff_controls_form_successive_quadratics_in_viewer(tmp_path):
    path = tmp_path / "type.otf"
    face(600, cubic=True).save(path)
    root = ET.fromstring(sample("A").to_svg(viewer_size=SIZE, viewer_font=path))
    glyph = root.find("{*}defs/{*}path")
    assert glyph.get("d") == "M0 0Q0 600 200 600Q400 600 400 0Z"
    assert placed(root)[0] == pytest.approx((-200, 700 / 1.394 - 900))


def test_collection_index_and_cli_agree(tmp_path, capsys):
    from fontTools.ttLib import TTCollection

    fonts = TTCollection()
    fonts.fonts = [face(500), face(800)]
    path = tmp_path / "type.ttc"
    fonts.save(path)
    doc = sample(align="topline left")
    one = doc.to_svg(viewer_size=SIZE, viewer_font=path)
    assert placed(ET.fromstring(one))[-1] == (500, -900)
    target = tmp_path / "screen.svg"
    doc.write_svg(target, viewer_size=SIZE, viewer_font=(path, 1))
    two = target.read_text()
    assert placed(ET.fromstring(two))[-1] == (800, -900)
    source = tmp_path / "sample.stp"
    source.write_bytes(doc.stp_bytes)
    args = [
        "svg",
        str(source),
        "--viewer-size",
        "720x480",
        "--force",
        "-o",
        str(target),
    ]
    assert main([*args, "--viewer-font", str(path), "--font-index", "1"]) == 0
    assert target.read_text() == two
    assert main([*args, "--font-index", "1"]) == 1
    assert "requires --viewer-font" in capsys.readouterr().err
    assert main([*args, "--viewer-font", str(path), "--font-index", "2"]) == 1
    assert target.read_text() == two


@pytest.mark.parametrize("value", ["ABC", "A\u0301", "한글", "AB\u200dA"])
def test_incomplete_or_complex_runs_fall_back_as_one_live_label(tmp_path, value):
    path = tmp_path / "face.ttf"
    face(600).save(path)
    root = ET.fromstring(sample(value).to_svg(viewer_size=SIZE, viewer_font=path))
    assert root.find(".//{*}use") is None
    assert root.find(".//{*}text").text == value


def test_font_map_takes_priority(tmp_path):
    path = tmp_path / "face.ttf"
    face(600).save(path)
    root = ET.fromstring(
        sample().to_svg(viewer_size=SIZE, viewer_font=path, font_map={"*": "Other"})
    )
    assert root.find(".//{*}use") is None
    assert root.find(".//{*}text").get("font-family").startswith("Other")


def test_invalid_files_and_font_aliases_do_not_destroy_data(tmp_path):
    path = tmp_path / "type.ttf"
    doc = sample()
    path.write_bytes(b"invalid")
    with pytest.raises(ValueError, match="viewer font"):
        doc.to_svg(viewer_size=SIZE, viewer_font=path)
    face(700).save(path)
    original = path.read_bytes()
    alias = tmp_path / "alias.svg"
    alias.hardlink_to(path)
    with pytest.raises(ValueError, match="differ"):
        doc.write_svg(alias, viewer_size=SIZE, viewer_font=path)
    source = tmp_path / "sample.stp"
    source.write_bytes(doc.stp_bytes)
    assert (
        main(
            [
                "svg",
                str(source),
                "--force",
                "--viewer-font",
                str(path),
                "--viewer-size",
                "720x480",
                "-o",
                str(alias),
            ]
        )
        == 1
    )
    assert path.read_bytes() == original
    for index in (1, -1, False):
        with pytest.raises(ValueError, match="index"):
            doc.to_svg(viewer_size=SIZE, viewer_font=(path, index))
    with pytest.raises(ValueError, match="viewer_size"):
        doc.to_svg(viewer_font=path)
