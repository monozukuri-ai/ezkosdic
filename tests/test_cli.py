import json
import subprocess
import sys

import pytest
from kosdic_data import LINE, TEXT, dib, exchange, pack, scene

import ezkosdic as kos


def cli(*args, success=True):
    result = subprocess.run(
        [sys.executable, "-m", "ezkosdic", *map(str, args)],
        capture_output=True,
        check=False,
    )
    assert result.returncode == (0 if success else 1), result.stderr
    assert b"Traceback" not in result.stderr
    return result


def test_inspect_and_extract(tmp_path):
    src = tmp_path / "demo.KOS"
    raw = scene(
        LINE, metadata=f"!DP('도면미리보기','{dib().hex()}','1','');", encoding="utf-8"
    )
    src.write_bytes(pack(raw))
    assert cli("--version").stdout.strip().decode() == kos.__version__
    info = json.loads(cli("inspect", src).stdout)
    assert info["checked"] == "header" and info["has_preview"]
    full = json.loads(cli("inspect", src, "--full").stdout)
    assert full["checked"] == "references" and full["preview_size"] == [2, 1]
    row = json.loads(cli("entity", src, 100).stdout)
    assert row["records"][0]["parameters"][1] == [{"reference": 1}, {"reference": 102}]
    with_marker = json.loads(cli("entity", src, 7).stdout)
    assert with_marker["records"][1]["parameters"] == [{"marker": "*"}]
    cli("entity", src, 9999, success=False)
    stp = tmp_path / "saved.stp"
    cli("stp", src, "-o", stp)
    assert stp.read_bytes() == raw
    png = tmp_path / "saved.png"
    cli("preview", src, "--output", png)
    assert png.read_bytes() == kos.loads(raw).preview_png()
    assert json.loads(cli("drawing", src, "--sheet", 15, "--view", 10).stdout)[
        "entities"
    ][0]["geometry"] == {"kind": "line", "start": [0, 0], "end": [3, 4]}
    cli("drawing", src, "--view", 11, success=False)


def test_cli_preserves_existing_files_and_reports_errors(tmp_path):
    src = tmp_path / "input.stp"
    src.write_bytes(scene(TEXT))
    out = tmp_path / "out.json"
    out.write_bytes(b"old")
    cli("drawing", src, "-o", out, success=False)
    assert out.read_bytes() == b"old"
    cli("preview", src, "--force", "-o", out, success=False)
    assert out.read_bytes() == b"old"
    cli("drawing", src, "--force", "-o", src, success=False)
    assert src.read_bytes() == scene(TEXT)
    cli("drawing", src, "--force", "-o", out)
    (item,) = json.loads(out.read_bytes())["entities"]
    assert item["geometry"]["text"] == "실외±"
    src.write_bytes(exchange("#1=FOO(#999);"))
    assert b"undefined" in cli("inspect", src, "--full", success=False).stderr
    repaired = json.loads(cli("inspect", src, "--full", "--recover").stdout)
    assert repaired["checked"] == "partial"
    assert repaired["diagnostics"][0]["code"] == "unresolved-reference"


def test_optional_export(tmp_path, monkeypatch):
    src = tmp_path / "demo.stp"
    src.write_bytes(scene(TEXT))
    result = cli("ir", src, "--no-validate", "--flatten")
    assert json.loads(result.stdout)["entities"][0]["text"] == "실외±"
    assert json.loads(result.stderr)["converted"] == 1
    monkeypatch.setitem(sys.modules, "cad2d_ir", None)
    doc = kos.readfile(src)
    assert doc.to_ir(validate=False).statistics.converted == 1
    with pytest.raises(ImportError, match=r"ezkosdic\[dxf\]"):
        doc.to_dxf()


def test_cli_writes_dxf(tmp_path):
    pytest.importorskip("cad2d_ir")
    ezdxf = pytest.importorskip("ezdxf")
    src = tmp_path / "demo.stp"
    src.write_bytes(scene(TEXT))
    out = tmp_path / "demo.dxf"
    result = cli("dxf", src, "--flatten", "-o", out)
    assert json.loads(result.stderr)["skipped"] == 0
    (text,) = ezdxf.readfile(out).modelspace().query("TEXT")
    assert text.dxf.text == "실외±"


def test_paper_and_layout_commands(tmp_path):
    from pathlib import Path
    from xml.etree import ElementTree

    src = Path(__file__).resolve().parents[1] / "examples" / "layout.stp"
    flat = json.loads(
        cli("drawing", src, "--space", "paper", "--clip-tolerance", "0.01").stdout
    )
    assert flat["space"] == "paper" and flat["clipped_count"] > 0
    assert [g["kind"] for g in flat["callouts"]] == ["linear", "linear", "leader"]
    doc = json.loads(cli("ir", src, "--space", "layout", "--no-validate").stdout)
    assert len(doc["layouts"][0]["viewports"]) == 2
    svg = tmp_path / "sheet.svg"
    cli("svg", src, "-o", svg)
    root = ElementTree.fromstring(svg.read_bytes())
    assert root.get("width") == "210mm"
    assert root.find(".//{*}clipPath") is not None
    cli("svg", src, "-o", svg, "--no-clip", "--view", 21, "--force")
    assert ElementTree.fromstring(svg.read_bytes()).find(".//{*}clipPath") is None
    cli("drawing", src, "--space", "paper", "--clip-tolerance", "nan", success=False)
    cli("svg", src, "-o", src, "--force", success=False)
    pytest.importorskip("cad2d_ir")
    ezdxf = pytest.importorskip("ezdxf")
    out = tmp_path / "page.dxf"
    cli("dxf", src, "--space", "layout", "--native-annotations", "-o", out)
    cad = ezdxf.readfile(out)
    assert len(cad.modelspace().query("DIMENSION")) == 2
    assert len(cad.modelspace().query("LEADER")) == 1
    assert cad.layout().name == "Assembly"


def test_cli_font_mapping_on_live_labels_and_style_tables(tmp_path):
    from xml.etree import ElementTree

    src = tmp_path / "text.stp"
    src.write_bytes(scene(TEXT))
    sheet = tmp_path / "render.svg"
    cli(
        "svg",
        src,
        "--font-map",
        "*=Default Name",
        "--font-map",
        "EXAMPLE.ttf=Local KR",
        "-o",
        sheet,
    )
    node = ElementTree.parse(sheet).find(".//{*}text")
    assert node.get("font-family").startswith("Local KR,")
    ir = cli("ir", src, "--font-map", "Example=KOSDICED.shx", "--no-validate")
    table = json.loads(ir.stdout)["tables"]["text_styles"]
    assert table["Plain"] == {"font": "KOSDICED.shx", "big_font": "KOSDICHD.shx"}
    result = cli(
        "svg",
        src,
        "--font-map",
        "*=../local.ttf",
        "-o",
        tmp_path / "bad.svg",
        success=False,
    )
    assert b"font mapping" in result.stderr
    out = tmp_path / "font.svg"
    cli("svg", src, "--shx-font", tmp_path / "missing.shx", "-o", out, success=False)
    assert not out.exists()


def test_viewer_text_cli_preserves_local_font_mapping(tmp_path):
    src = tmp_path / "text.stp"
    src.write_bytes(scene(TEXT))
    out = tmp_path / "live.svg"
    cli("svg", src, "--viewer-text", "--font-map", "*=Local KR", "-o", out)
    assert out.read_text(encoding="utf-8") == kos.readfile(src).to_svg(
        viewer_text=True, font_map={"*": "Local KR"}
    )


def test_cli_dxf_font_pair(tmp_path):
    pytest.importorskip("cad2d_ir")
    ezdxf = pytest.importorskip("ezdxf")
    src = tmp_path / "text.stp"
    src.write_bytes(scene(TEXT))
    out = tmp_path / "labels.dxf"
    cli("dxf", src, "--font-map", "Example=KOSDICHD.shx", "-o", out)
    style = ezdxf.readfile(out).styles.get("Plain").dxf
    assert (style.font, style.bigfont) == ("KOSDICED.shx", "KOSDICHD.shx")


def test_shx_extra_is_optional(tmp_path, monkeypatch):
    doc = kos.loads(scene(TEXT))
    monkeypatch.setitem(sys.modules, "ezdxf.fonts", None)
    assert "실외±" in doc.to_svg()
    with pytest.raises(ImportError, match=r"ezkosdic\[shx\]"):
        doc.to_svg(shx_fonts=[tmp_path / "unused.shx"])
