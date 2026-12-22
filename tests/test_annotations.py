import math

import pytest
from kosdic_data import DIMENSION, LEADER, scene

import ezkosdic as kos


def test_associated_dimension_and_inverse_terminators():
    d = kos.loads(scene(DIMENSION, scale="1.5,2."))
    dr = d.to_drawing()
    (dimension,) = dr.callouts
    assert dimension.kind == "linear" and dimension.id == 101
    assert (
        dimension.source.placement_path == (24,) and dimension.source.layer == "Edges"
    )
    assert dimension.related_ids == (129,)
    assert dimension.labels == ("60 REF",)
    assert [p.role for p in dimension.parts] == [
        "extension_line",
        "extension_line",
        "dimension_line",
        "text",
        "terminator",
        "terminator",
    ]
    assert dimension.parts[2].flags == (True, True)
    assert dimension.parts[3].text_role == "dimension value"
    assert [p.end_role for p in dimension.parts[-2:]] == ["origin", "target"]
    assert all(p.annotated_curve == 104 for p in dimension.parts[-2:])
    assert dimension.parts[-1].transform == (0.75, 0.0, 0.0, 1.0, 105.0, 46.0)
    (m,) = dimension.measurements
    assert m.value == 0 and m.lower == -0.1 and m.upper == 0.2 and m.unit_id == 7
    assert m.reference_points == ((15.0, 20.0), (105.0, 20.0))
    assert m.direction == (1.0, 0.0)
    assert [e.kind for e in dr.entities] == [
        "line",
        "line",
        "line",
        "text",
        "fill",
        "fill",
    ]
    assert all(e.source.callout_id == 101 and e.layer == "Edges" for e in dr.entities)
    assert dr.entities[-1].geometry.loops[0][0].geometry.points[0] == (105.0, 46.0)
    assert dr.entities[3].geometry.insert == (60.0, 52.0)
    assert not dr.diagnostics
    r = d.to_ir(preserve_blocks=False)
    assert r.statistics == kos.Statistics(6, 0, 0, 0)
    assert (
        r.document["source"]["metadata"]["callouts"][0]["measurements"][0]["value"] == 0
    )
    assert r.document["entities"][-1]["source"]["metadata"]["role"] == "terminator"


def test_distinct_occurrences_and_direct_references_are_not_repeated():
    data = DIMENSION.replace("#103,#104)", "#103,#104,#121,#121)")
    dr = kos.loads(scene(data, root="#25,#25")).to_drawing()
    assert len(dr.callouts) == 2
    assert len(dr.entities) == 12
    assert [c.source.parent_placement for c in dr.callouts] == [0, 1]
    assert [c.source.order for c in dr.callouts] == [1, 9]


@pytest.mark.parametrize(
    ("record", "kind"),
    [
        ("LINEAR_DIMENSION", "linear"),
        ("ANGULAR_DIMENSION", "angular"),
        ("RADIUS_DIMENSION", "radius"),
        ("DIAMETER_DIMENSION", "diameter"),
        ("LEADER_DIRECTED_DIMENSION", "leader_dimension"),
    ],
)
def test_dimension_subtypes_are_retained(record, kind):
    data = scene(DIMENSION.replace("LINEAR_DIMENSION", record))
    assert kos.loads(data).to_paper().callouts[0].kind == kind


def test_suppressed_dimension_parts_are_visible_on_request_only():
    body = DIMENSION.replace(
        "PROJECTION_CURVE()REPRESENTATION_ITEM('T')",
        "PROJECTION_CURVE()REPRESENTATION_ITEM('F')",
        1,
    )
    body = body.replace("'T;T'", "'F;F'").replace(
        ".ORIGIN.)REPRESENTATION_ITEM('T')", ".ORIGIN.)REPRESENTATION_ITEM('F')"
    )
    doc = kos.loads(scene(body))
    dr = doc.to_drawing()
    assert dr.hidden_count == 4
    assert [e.source.item_id for e in dr.entities] == [103, 130]
    all_parts = doc.to_drawing(include_hidden=True)
    assert [e.source.item_id for e in all_parts.entities if not e.visible] == [
        102,
        104,
        121,
        122,
    ]
    assert [p.enabled for p in dr.callouts[0].parts] == [
        False,
        True,
        False,
        True,
        False,
        False,
    ]


@pytest.mark.parametrize(
    ("flags", "shown"),
    [("T;T", [104, 121, 122]), ("F;T", [104, 122]), ("T;F", [104, 121]), ("F;F", [])],
)
def test_continuous_dimension_line_endpoint_flags(flags, shown):
    for explicit in (True, False):
        body = DIMENSION.replace("T;T", flags)
        if not explicit:
            body = body.replace(".ORIGIN.", "$").replace(".TARGET.", "$")
        dr = kos.loads(scene(body)).to_drawing()
        assert [
            e.source.item_id
            for e in dr.entities
            if e.source.role in {"dimension_line", "terminator"}
        ] == shown
        assert sum(e.source.role == "extension_line" for e in dr.entities) == 2


@pytest.mark.parametrize(("flags", "visible"), [("T;F", 104), ("F;T", 158)])
def test_display_flags_on_two_dimension_lines(flags, visible):
    body = (
        DIMENSION.replace("#103,#104)", "#103,#104,#158)")
        .replace("'T;T'", f"'{flags}'")
        .replace("#114,#115", "#114,#160")
        + f"""
    #158=DIMENSION_CURVE('{flags}',(#35),#159);
    #159=POLYLINE('',(#161,#115));
    #160=CARTESIAN_POINT('',(32.,23.));
    #161=CARTESIAN_POINT('',(48.,23.));
    """
    )
    dr = kos.loads(scene(body)).to_drawing()
    assert [
        e.source.item_id for e in dr.entities if e.source.role == "dimension_line"
    ] == [visible]
    assert dr.hidden_count == (3 if visible == 158 else 1)


@pytest.mark.parametrize(
    ("symbol", "kind"),
    [
        ("filled arrow", "fill"),
        ("unfilled arrow", "polyline"),
        ("open arrow", "polyline"),
        ("filled dot", "fill"),
        ("filled box", "fill"),
        ("dimension origin", "circle"),
        ("blanked box", "polyline"),
        ("blanked dot", "circle"),
        ("blanked arrow", "polyline"),
        ("slash", "line"),
        ("integral symbol", "arc"),
    ],
)
def test_predefined_terminators(symbol, kind):
    doc = kos.loads(scene(LEADER.replace("open arrow", symbol)))
    dr = doc.to_drawing()
    assert not dr.diagnostics
    (leader,) = dr.callouts
    assert leader.kind == "leader" and leader.labels == ("A",)
    assert leader.parts[-1].symbol == symbol
    edge = dr.entities[-1]
    assert edge.kind == kind and edge.source.role == "terminator"
    if symbol == "open arrow":
        a, tip, b = edge.geometry.points
        assert tip == (15.0, 15.0)
        assert math.dist(a, b) == pytest.approx(2.5)
        assert math.dist(tip, ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)) == pytest.approx(
            7.5
        )
    assert doc.to_ir().statistics.skipped == 0


def test_custom_terminator_and_balloon_in_paper_space():
    data = (
        LEADER.replace("#102,#103)", "#102,#103,#121)").replace(
            "DEFINED_SYMBOL('',#108,#109)", "ANNOTATION_SYMBOL('',#122,#109)"
        )
        + """
    #120=CIRCLE('',#113,5.);
    #121=ANNOTATION_CURVE_OCCURRENCE('',(#35),#120);
    #122=SYMBOL_REPRESENTATION_MAP(#3,#123);
    #123=DRAUGHTING_SYMBOL_REPRESENTATION('Ring',(#124),#9);
    #124=ANNOTATION_CURVE_OCCURRENCE('',(#35),#125);
    #125=CIRCLE('',#3,1.5);
    """
    )
    dr = kos.loads(scene(data)).to_paper()
    assert not dr.diagnostics
    assert dr.callouts[0].kind == "balloon_leader"
    assert dr.callouts[0].parts[-1].symbol == "Ring"
    assert [p.definition_id for p in dr.placements] == [21, 123]
    dot = dr.entities[-1]
    assert dot.source.role == "terminator" and dot.source.callout_id == 101
    assert dot.geometry.center == (15.0, 15.0) and dot.geometry.radius == pytest.approx(
        1.5
    )
    assert dr.entities[-2].source.role == "balloon"


def test_invalid_part_and_unknown_symbol_leave_siblings_intact():
    data = LEADER.replace("#102,#103)", "#102,#103,#101)").replace(
        "open arrow", "unknown"
    )
    dr = kos.loads(scene(data)).to_drawing()
    assert [e.kind for e in dr.entities] == ["polyline", "text"]
    assert dr.skipped_count == 2
    assert {d.code for d in dr.diagnostics} == {"cyclic-reference", "unsupported-item"}


def test_observed_legacy_terminator_profile_and_integral_continuity():
    def rendered(name, version="1.1"):
        data = scene(LEADER.replace("open arrow", name)).replace(
            b"KOSDIC : 1.2", f"KOSDIC : {version}".encode()
        )
        return [
            e
            for e in kos.loads(data).to_drawing().entities
            if e.source.role == "terminator"
        ]

    (tip,) = rendered("open arrow")
    a, _, b = tip.geometry.points
    assert math.dist(a, b) == pytest.approx(5.0)
    (tick,) = rendered("slash")
    assert math.dist(tick.geometry.start, tick.geometry.end) == pytest.approx(
        math.sqrt(2) * 2.5
    )
    (new_tick,) = rendered("slash", "1.2")
    assert math.dist(new_tick.geometry.start, new_tick.geometry.end) == pytest.approx(
        2.5
    )
    first, last = rendered("integral symbol")

    def at(arc, t):
        return tuple(
            c + arc.radius * x for c, x in zip(arc.center, (math.cos(t), math.sin(t)))
        )

    assert at(first.geometry, first.geometry.end_angle) == pytest.approx((15.0, 15.0))
    assert at(last.geometry, last.geometry.start_angle) == pytest.approx((15.0, 15.0))
    assert first.geometry.radius == pytest.approx(7.5)
    assert first.geometry.sweep == pytest.approx(-last.geometry.sweep)
    assert first.source.approximation
