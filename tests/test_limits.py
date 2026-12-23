import pytest
from kosdic_data import exchange, scene

import ezkosdic as kos
from ezkosdic import _core


def squares(count):
    """Closed squares on a grid: six instances and four edges each."""
    rows = []
    items = []
    for n in range(count):
        base = 100 + 6 * n
        x, y = (n % 300) * 0.4, (n // 300) * 0.3
        corners = ((x, y), (x + 0.3, y), (x + 0.3, y + 0.2), (x, y + 0.2))
        for k, (px, py) in enumerate(corners):
            rows.append(f"#{base + k}=CARTESIAN_POINT('',({px:.1f},{py:.1f}));")
        refs = ",".join(f"#{base + k}" for k in (0, 1, 2, 3, 0))
        rows.append(f"#{base + 4}=POLYLINE('',({refs}));")
        rows.append(f"#{base + 5}=STYLED_ITEM('Edges',(#35),#{base + 4});")
        items.append(f"#{base + 5}")
    return scene("\n".join(rows), items=",".join(items))


def test_documented_limits():
    assert _core.MAX_FILE_BYTES == 128 * 1024 * 1024
    assert _core.MAX_ENTITIES == 1_000_000
    assert _core.MAX_TOKENS == 16_000_000


def test_sheet_beyond_the_first_alpha_limits():
    # 420,000 instances and 280,000 clipped edges. The first alpha stopped
    # at 400,000 instances, four million tokens and three million work units.
    doc = kos.loads(squares(70_000), preview=False)
    assert doc.info.entity_count > 420_000
    for space in ("model", "paper"):
        drawing = doc.to_drawing(space=space)
        assert len(drawing.entities) == 70_000
        assert not drawing.diagnostics
    outlined = doc.to_paper(stroke_mode="outline")
    assert len(outlined.entities) == 70_000


def test_too_many_instances():
    points = "\n".join(
        f"#{n}=CARTESIAN_POINT('',(0.,0.));" for n in range(1, _core.MAX_ENTITIES + 2)
    )
    with pytest.raises(kos.ParseError, match="limit exceeded: entity count"):
        kos.loads(exchange(points), preview=False)
    # The header alone stays readable.
    assert kos.inspect(exchange(points)).schema == "KOSDIC"
