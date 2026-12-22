"""Exercise the same small example as the README."""

from pathlib import Path

import ezkosdic as kos

PLATE = Path(__file__).resolve().parents[1] / "examples" / "plate.stp"


def test_plate_example():
    doc = kos.readfile(PLATE)
    assert doc.info.schema == "KOSDIC"
    assert doc.info.metadata[0].value == "Plate with two holes"
    assert doc.entity(33).references == (1, 30, 31, 32, 1)
    drawing = doc.to_drawing()
    assert not drawing.diagnostics
    assert [e.kind for e in drawing.entities] == [
        "polyline",
        "circle",
        "circle",
        "text",
        "fill",
    ]
    a, b = drawing.of_kind("circle")
    assert a.geometry == kos.Circle((15.0, 40.0), 6.0)
    assert b.geometry == kos.Circle((105.0, 40.0), 6.0)
    assert a.entity_id == b.entity_id == 37
    assert a.source.placement_path == (48,)
    assert b.source.placement_path == (49,)
    (label,) = drawing.of_kind("text")
    assert label.geometry.text == "도면 01"
    assert label.geometry.insert == (60.0, 42.0)
    assert label.layer == "Label"
    result = doc.to_ir(validate=False)
    assert label.geometry.font == "Standard"
    assert result.document["tables"]["text_styles"]["Standard"] == {
        "font": "gulim.ttc",
        "family": "Dotum",
    }
    assert result.statistics == kos.Statistics(5, 0, 0, 0)
    assert len(result.document["tables"]["blocks"]) == 1
