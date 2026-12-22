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


def latin(path, mark=MARK):
    glyphs = {0: HEADER, 32: SPACE, 65: mark, 66: BOW}
    prefix = LATIN + struct.pack("<HHH", 0, 66, len(glyphs))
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
