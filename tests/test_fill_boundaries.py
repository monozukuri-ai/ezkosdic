"""KOSCAD can include a redundant outline and a last loose boundary edge."""

from itertools import pairwise

import pytest
from kosdic_data import scene

import ezkosdic as kos


def multi_fill(*loops):
    body = [
        "#101=(ANNOTATION_FILL_AREA_OCCURRENCE($)REPRESENTATION_ITEM('Edges')STYLED_ITEM((#102),#100));",
        "#102=PRESENTATION_STYLE_ASSIGNMENT((#103));",
        "#103=FILL_AREA_STYLE('',(#104));",
        "#104=FILL_AREA_STYLE_COLOUR('',#30);",
    ]
    refs = []
    for index, points in enumerate(loops):
        ids = []
        for j, (p, q) in enumerate(pairwise(points)):
            i = 1000 + 100 * index + j * 4
            for k, (x, y) in enumerate([p, q]):
                body.append(f"#{i + k}=CARTESIAN_POINT('',({float(x)},{float(y)}));")
            body.append(f"#{i + 2}=POLYLINE('',(#{i},#{i + 1}));")
            body.append(f"#{i + 3}=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.T.,#{i + 2});")
            ids.append(f"#{i + 3}")
        body.append(f"#{200 + index}=COMPOSITE_CURVE('',({','.join(ids)}),.U.);")
        refs.append(f"#{200 + index}")
    body.append(f"#100=ANNOTATION_FILL_AREA('',({','.join(refs)}));")
    return kos.loads(scene("\n".join(body)))


SQUARE = [(1, 1), (5, 1), (5, 5), (1, 5), (1, 1)]
DUPLICATE = [(5, 1), (1, 1)]
HOLE = [(2, 2), (2, 3), (3, 3), (3, 2), (2, 2)]


@pytest.mark.parametrize("end", [(1, 1), (1, 1 + 2e-9)])
def test_redundant_final_edge_is_not_an_open_hole(end):
    doc = multi_fill(SQUARE, HOLE, [(5, 1), end])
    drawing = doc.to_paper(clip=False)
    fill = next(drawing.of_kind("fill")).geometry
    assert fill.closed and len(fill.loops) == 2
    assert drawing.normalized_closures == 1
    assert not drawing.diagnostics
    assert 'fill-rule="evenodd"' in doc.to_svg()
    assert len(doc.entity(100).record("ANNOTATION_FILL_AREA").parameters[1]) == 3


@pytest.mark.parametrize("end", [(1, 2), (1, 1.0001)])
def test_distinct_or_partial_open_edges_remain_diagnosed(end):
    drawing = multi_fill(SQUARE, [(5, 1), end]).to_paper(clip=False)
    assert not next(drawing.of_kind("fill")).geometry.closed
    assert "open-fill" in {d.code for d in drawing.diagnostics}


def test_arrow_with_both_shaft_and_outline_keeps_the_full_silhouette():
    arrow = [(5, 1), (1, 1), (1, 5), (5, 5), (7, 3), (5, 1)]
    d = multi_fill(SQUARE, arrow, HOLE, DUPLICATE).to_paper(clip=False)
    fill = next(d.of_kind("fill")).geometry
    assert d.normalized_closures == 2
    assert [len(ring) for ring in fill.loops] == [5, 4]
    assert fill.closed


def test_an_inward_notch_is_not_an_extension():
    notch = [(5, 1), (1, 1), (1, 5), (5, 5), (3, 3), (5, 1)]
    d = multi_fill(SQUARE, notch, DUPLICATE).to_paper(clip=False)
    assert [len(ring) for ring in next(d.of_kind("fill")).geometry.loops] == [4, 5]


def mixed_duplicate(tail):
    doc = multi_fill(SQUARE, list(reversed(SQUARE)), tail)
    # Reverse one occurrence only. The stored traversal is now discontinuous.
    return kos.loads(doc.stp_bytes.replace(b".T.,#1102", b".F.,#1102"))


def test_retraced_edge_following_an_exact_duplicate_of_a_closed_ring():
    doc = mixed_duplicate([(1, 1), (5, 1), (1, 1)])
    d = doc.to_drawing()
    (fill,) = d.of_kind("fill")
    assert d.normalized_closures == 2 and not d.diagnostics
    assert fill.geometry.closed and len(fill.geometry.loops) == 1
    assert len(doc.entity(100).record("ANNOTATION_FILL_AREA").parameters[1]) == 3


def test_mixed_duplicate_requires_a_matching_retraced_edge():
    doc = mixed_duplicate([(1, 1), (4, 1), (1, 1)])
    d = doc.to_drawing()
    (fill,) = d.of_kind("fill")
    assert not fill.geometry.closed and len(fill.geometry.loops) == 3
    assert not d.normalized_closures


def hatch(*edges):
    body = """
#101=(ANNOTATION_FILL_AREA_OCCURRENCE($)REPRESENTATION_ITEM('Edges')STYLED_ITEM((#102),#100));
#102=PRESENTATION_STYLE_ASSIGNMENT((#103));
#103=FILL_AREA_STYLE('Hatch',(#104));
#104=FILL_AREA_STYLE_HATCHING('',#32,#105,#1,#1,0.);
#105=ONE_DIRECTION_REPEAT_FACTOR('',#106);
#106=VECTOR('',#107,2.);
#107=DIRECTION('',(0.,1.));
#100=ANNOTATION_FILL_AREA('',(#200));
#700=CIRCLE('',#3,10.);
"""
    ids = []
    for n, edge in enumerate(edges):
        i = 1000 + n * 4
        if edge is None:
            body += f"#{i + 2}=TRIMMED_CURVE('',#700,(PARAMETER_VALUE(0.)),(PARAMETER_VALUE(3.141592653589793)),.T.,.PARAMETER.);\n"
        else:
            for j, (x, y) in enumerate(edge):
                body += f"#{i + j}=CARTESIAN_POINT('',({float(x)},{float(y)}));\n"
            body += f"#{i + 2}=POLYLINE('',(#{i},#{i + 1}));\n"
        body += f"#{i + 3}=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.T.,#{i + 2});\n"
        ids.append(f"#{i + 3}")
    body += f"#200=COMPOSITE_CURVE('',({','.join(ids)}),.U.);"
    return kos.loads(scene(body))


def test_trim_hatch_to_endpoints_on_the_original_arc():
    import math

    doc = hatch(None, ((0, 7), (6, 8)), ((0, 7), (-6, 8)))
    drawing = doc.to_drawing()
    fill = next(drawing.of_kind("fill")).geometry
    assert fill.closed and fill.reordered_loops == 1
    assert [d.code for d in drawing.diagnostics] == ["trimmed-hatch"]
    arc, left, right = fill.loops[0]
    assert arc.geometry.start_angle == pytest.approx(math.atan2(8, 6))
    assert arc.geometry.sweep == pytest.approx(2 * math.asin(0.6))
    assert left.geometry.start == (-6, 8) and right.geometry.end == (6, 8)
    assert b"3.141592653589793" in doc.raw_entity(1002)
    assert "<pattern" in doc.to_svg()
    result = doc.to_ir(preserve_blocks=False, validate=False)
    assert result.document["entities"][0]["kind"] == "HATCH"


def test_trim_a_unique_remaining_pair_at_its_actual_crossing():
    doc = hatch(
        ((0, 1), (7, 1)),
        ((5, 0), (5, 5)),
        ((5, 5), (1, 5)),
        ((1, 5), (1, 1)),
    )
    fill = next(doc.to_drawing().of_kind("fill")).geometry
    assert fill.closed
    assert [p.geometry.start for p in fill.loops[0]] == [(1, 1), (5, 1), (5, 5), (1, 5)]


@pytest.mark.parametrize(
    "edges",
    [
        [((0, 1), (4, 1)), ((5, 0), (5, 5)), ((5, 5), (1, 5)), ((1, 5), (1, 1))],
        [None, ((0, 7), (6, 8)), ((0, 7), (-6, 8)), ((0, 7), (0, 10))],
        [None, ((0, 7), (6, 9)), ((0, 7), (-6, 9))],
    ],
)
def test_hatch_with_a_gap_or_ambiguous_branch_is_not_interpolated(edges):
    d = hatch(*edges).to_drawing()
    assert not next(d.of_kind("fill")).geometry.closed
    assert [diag.code for diag in d.diagnostics] == ["open-fill"]


def fitted(gap, sense=".CONTINUOUS."):
    return kos.loads(
        scene(
            f"""
#100=ANNOTATION_FILL_AREA('',(#105));
#101=(ANNOTATION_FILL_AREA_OCCURRENCE($)REPRESENTATION_ITEM('Edges')STYLED_ITEM((#102),#100));
#102=PRESENTATION_STYLE_ASSIGNMENT((#103));
#103=FILL_AREA_STYLE('',(#104));
#104=FILL_AREA_STYLE_COLOUR('',#30);
#105=COMPOSITE_CURVE('',(#106,#107),.U.);
#106=COMPOSITE_CURVE_SEGMENT({sense},.T.,#108);
#107=COMPOSITE_CURVE_SEGMENT(.CONTINUOUS.,.T.,#109);
#108=BEZIER_CURVE('',3,(#1,#110,#111,#112,#113),.UNSPECIFIED.,.F.,.F.);
#109=BEZIER_CURVE('',3,(#114,#115,#116,#117,#1),.UNSPECIFIED.,.F.,.F.);
#110=CARTESIAN_POINT('',(2.,4.));
#111=CARTESIAN_POINT('',(4.,4.));
#112=CARTESIAN_POINT('',(6.,4.));
#113=CARTESIAN_POINT('',(10.,0.));
#114=CARTESIAN_POINT('',(10.,{gap}));
#115=CARTESIAN_POINT('',(6.,-4.));
#116=CARTESIAN_POINT('',(4.,-4.));
#117=CARTESIAN_POINT('',(2.,-4.));
"""
        )
    )


def test_continuous_multi_span_splines_can_share_a_join_with_a_diagnostic():
    d = fitted(0.000004).to_drawing()
    fill = next(d.of_kind("fill"))
    assert fill.geometry.closed and fill.source.approximation
    assert [diag.code for diag in d.diagnostics] == ["joined-spline-fill"]
    a, b = fill.geometry.loops[0]
    assert (
        a.geometry.control_points[-1] == b.geometry.control_points[0] == (10, 0.000002)
    )


def test_spline_gap_outside_tolerance_or_missing_continuity_is_not_closed():
    for doc in [fitted(0.00004), fitted(0.000004, ".DISCONTINUOUS.")]:
        d = doc.to_drawing()
        assert [diag.code for diag in d.diagnostics] == ["open-fill"]


def test_zero_area_subloop_does_not_discard_the_valid_exterior_on_export():
    data = multi_fill(SQUARE, HOLE).stp_bytes.replace(
        b"#201=COMPOSITE_CURVE('',(#1103,#1107,#1111,#1115),.U.);",
        b"#201=POLYLINE('',(#1100,#1101,#1100));",
    )
    doc = kos.loads(data)
    (item,) = doc.to_drawing().of_kind("fill")
    assert item.geometry.closed and len(item.geometry.loops) == 2
    result = doc.to_ir(preserve_blocks=False, validate=False)
    (hatch,) = result.document["entities"]
    assert hatch["kind"] == "HATCH" and len(hatch["loops"]) == 1
    (note,) = result.diagnostics
    assert note.code == "export-approximation" and "zero area" in note.message
    assert b"#1100,#1101,#1100" in doc.raw_entity(201)
