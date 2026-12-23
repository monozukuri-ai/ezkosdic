"""Device coordinates and clipping for KOSDIC 1.1 preview hairlines."""

import math
from dataclasses import replace
from itertools import pairwise

import pytest

import ezkosdic as kos
from ezkosdic._preview_pen import HatchPen
from ezkosdic._svg_viewer import ViewerWindow, hatch_bounds


@pytest.mark.parametrize(
    "end,path",
    [
        ((5, 0), "M0 0h6v1h-6Z"),
        ((0, 5), "M0 0h1v6h-1Z"),
        ((4, 2), "M0 -0.5L5 2v1L0 0.5Z"),
        ((2, 4), "M0 0h1L3.5 5h-1Z"),
        ((4, -2), "M0 0L5 -2.5v1L0 1Z"),
        ((-2, 4), "M0.5 0h1L-1 5h-1Z"),
        ((0, 0), "M0 0h1v1h-1Z"),
    ],
)
def test_device_pen_includes_both_endpoints_in_either_direction(end, path):
    from ezkosdic._preview_pen import _strip

    assert _strip((0, 0), end) == _strip(end, (0, 0)) == path


@pytest.mark.parametrize(
    ("dx", "dy", "offset"),
    [
        (5, -2, 0),  # no halfway position
        (3, 3, 0),
        (0, 0, 0),
        (8, -4, -0.25),  # prefer the upper row at unit rise
        (4, 8, 0.25),  # and right column on a steep binary slope
        (16, 12, 0.125),
        (-16, -12, -0.125),
        (3, 18, -1 / 12),
        (-3, -18, 1 / 12),
    ],
)
def test_midpoint_bias_resolves_only_exact_ties(dx, dy, offset):
    from ezkosdic._preview_pen import pen_bias

    shift = pen_bias(dx, dy)
    assert shift == pytest.approx(offset)
    length = max(abs(dx), abs(dy))
    minor = dx if abs(dx) < abs(dy) else dy
    for j in range(length):
        lo, remainder = divmod(j * minor, length)
        bump = remainder * 2 > length or (remainder * 2 == length and shift > 0)
        assert math.floor(j * minor / length + shift + 0.5) == lo + bump


@pytest.mark.parametrize(
    ("run", "rise"),
    [
        (20, 1),
        (31, -30),
        (33, 1),
        (54, -23),
        (63, 30),
        (108, 61),
        (251, 117),
        (256, -7),
    ],
)
@pytest.mark.parametrize("steep", [False, True])
def test_strip_edges_stay_off_pixel_centres_at_browser_precision(run, rise, steep):
    from fractions import Fraction

    from ezkosdic._preview_pen import _strip, pen_bias

    end = (rise, run) if steep else (run, rise)
    path = _strip((0, 0), end)
    offset = pen_bias(*end)
    current = 0
    for piece in path[:-1].split("Z"):
        if steep:
            start, stop = piece[1:].removesuffix("h-1").split("h1L")
            left, lo = map(float, start.split())
            right, hi = map(float, stop.split())
            right -= 1
        else:
            start, stop = piece[1:].split("v1L")[0].split("L")
            lo, left = map(float, start.split())
            hi, right = map(float, stop.split())
        assert lo == current and hi > lo and hi.is_integer()
        assert (left * 64).is_integer() and (right * 64).is_integer()
        for j in range(current, int(hi)):
            edge = left + (j + 0.5 - lo) * (right - left) / (hi - lo)
            target = Fraction(j * rise, run)
            whole = math.floor(target)
            halfway = target - whole == Fraction(1, 2)
            row = whole + (offset > 0 if halfway else target - whole > Fraction(1, 2))
            assert abs(edge - row) < 0.5 - 1 / 64
        current = int(hi)
    assert current == run + 1
    assert _strip((0, 0), (10**8, 10**8 - 1)).count("Z") == 1


@pytest.mark.parametrize(
    ("end", "alt"),
    [
        ((16, 12), [(2, 1), (6, 4), (10, 7), (14, 10)]),
        ((3, 18), [(1, 3), (2, 9), (3, 15)]),
    ],
)
def test_reversing_ties_needs_consistent_support_and_leaves_the_line_intact(end, alt):
    np = pytest.importorskip("numpy")
    pytest.importorskip("PIL")
    from ezkosdic._preview_fit import PreviewFit
    from ezkosdic._preview_pen import _strip, hairline

    device = grid()
    ink = np.zeros((101, 101), dtype=bool)
    start = (0, 0)
    line = kos.Line((0, 100), (end[0], 100 - end[1]))
    ordinary = _strip(start, end)
    reverse = _strip(end, start)
    assert ordinary != reverse
    assert hairline(device, line, None) == (ordinary, False)
    for x, y in alt:
        ink[y, x] = True
    fit = PreviewFit(device, ink)
    assert hairline(device, line, fit) == (reverse, True)
    assert not fit.reverse_ties(end, start)
    assert not fit.reverse_ties((0, 0), (100_000_000, 75_000_000))
    fit.remaining_segments = 0
    assert hairline(device, line, fit) == (ordinary, False)
    # One conflicting sample or a solid background is insufficient.
    ink[alt[0][1], alt[0][0]] = False
    assert not PreviewFit(device, ink).reverse_ties(start, end)
    assert not PreviewFit(device, np.ones_like(ink)).reverse_ties(start, end)


def test_preview_hairline_closes_once_and_preserves_retraced_edges():
    from ezkosdic._preview_pen import hairline

    grid = ViewerWindow.preview((101, 101), 0, 100, 100, 100, centres=True)
    points = ((0, 100), (25, 100), (25, 50))
    original = kos.Polyline(points, True)
    path, fitted = hairline(grid, original, None)
    assert path.startswith("M0 0h26v1h-26ZM25 0h1v51h-1Z")
    assert path.count("M") == 3 and not fitted
    explicit = kos.Polyline((*points, points[0]), True)
    assert hairline(grid, explicit, None) == (path, False)
    back = kos.Polyline((points[0], points[1], points[0]), False)
    assert hairline(grid, back, None) == ("M0 0h26v1h-26Z" * 2, False)
    assert original.points == points
    # There is no work proportional to the length of a long line.
    far = kos.Line((0, 100), (100_000_000, 100))
    assert hairline(grid, far, None)[0].count("M") == 1
    assert hairline(grid, kos.Line((0, 0), (1e40, 1)), None) is None


def test_preview_mask_includes_both_possible_boundary_columns():

    grid = ViewerWindow.preview((240, 160), 0, 80, 120, 80, centres=True)
    points = ((60, 0), (60 + 1e-12, 0), (60 + 1e-12, 80), (60, 80))
    assert grid.mask(points) == ((59.5, 0), (60.5, 0), (60.5, 80), (59.5, 80))
    assert grid.mask(((0, 0), (1, 2), (3, 4))) == ((0, 0), (1, 2), (3, 4))


def grid():
    # Paper coordinates 0..100 map to the centres of pixels 0..100.
    return ViewerWindow.preview((101, 101), 0, 100, 100, 100, centres=True)


@pytest.mark.parametrize("sweep", [math.tau, -math.tau, math.pi / 2, -math.pi / 2])
def test_ellipse_pen_retains_a_reflected_oblique_basis_and_phase(sweep):
    from ezkosdic._preview_pen import ellipse_axes, ellipse_pen, strips

    window = grid()
    # (30, 0) and (18, -24) both have length 30 but the maximum
    # stretch of the pair is sqrt(1440), giving 45 steps per turn.
    ellipse = kos.Ellipse((50, 50), (30, 0), (18, -24), math.pi / 2, sweep)
    a, b, radius = ellipse_axes(window, ellipse)
    assert a == pytest.approx((30, 0))
    assert b == pytest.approx((18, 24))
    assert radius == pytest.approx(math.sqrt(1440))
    n = 45 if abs(sweep) == math.tau else 12
    points = tuple(
        (
            math.floor(50.5 + 30 * math.cos(t) + 18 * math.sin(t) + 1e-8),
            math.floor(50.5 + 24 * math.sin(t) + 1e-8),
        )
        for t in (math.pi / 2 + sweep * j / n for j in range(n + 1))
    )
    assert points[0] == (68, 74)
    window.remaining_chords = n
    assert ellipse_pen(window, ellipse) == strips(points)
    assert window.remaining_chords == 0
    assert ellipse_pen(window, ellipse) is None


def test_ellipse_pen_minimum_count_and_safe_fallbacks():
    from ezkosdic._preview_pen import ellipse_pen

    window = grid()
    small = kos.Ellipse((50, 50), (10, 0), (0, 8), 0, math.tau)
    window.remaining_chords = 33
    for curve in (
        replace(small, axis_x=(0, 0), axis_y=(0, 0)),
        replace(small, axis_x=(1, 2), axis_y=(2, 4)),
        replace(small, axis_y=(0, 0.25)),
        replace(small, axis_x=(1000, 0)),
        replace(small, axis_x=(math.inf, 0)),
        replace(small, center=(1e40, 1)),
        replace(small, start_param=math.nan),
        replace(small, sweep=0),
        replace(small, sweep=math.tau * 2),
    ):
        assert ellipse_pen(window, curve) is None
    assert window.remaining_chords == 33
    assert ellipse_pen(window, small).count("Z") == 33
    assert window.remaining_chords == 0


def pattern(*loops, angle=0.0, y=50.0, dashes=()):
    offset = -150 * math.sin(angle), 150 * math.cos(angle)
    line = kos.HatchLine(0, angle, (0, 0), (50, y), offset, dashes, "black", 0)
    paths = tuple(
        tuple(kos.Segment(i, c) for i, c in enumerate(curves)) for curves in loops
    )
    return kos.Fill(paths, "Stripe", (line,), True, 0)


def hatch(fill, window):
    (line,) = fill.pattern_lines
    pen = HatchPen.create(window, fill, line)
    assert pen is not None
    return window.hatch(line, hatch_bounds(fill), pen=pen)


@pytest.mark.parametrize("angle", [0.0, math.pi / 2, math.pi, -math.pi / 2])
def test_device_hatch_keeps_nested_circular_holes_in_both_directions(angle):
    center = (50, 50)
    outer = (kos.Circle(center, 40),)
    inner = tuple(kos.Arc(center, 10, a, -math.pi) for a in (0, -math.pi))
    # A third, nested loop must make the small central island visible.
    island = (kos.Circle(center, 2),)
    fill = pattern(inner, island, outer, angle=angle)
    window = grid()
    strokes = hatch(fill, window)
    if abs(math.sin(angle)) < 0.5:
        expected = ["M10 50h31v1h-31", "M48 50h5v1h-5", "M60 50h31v1h-31"]
    else:
        expected = ["M50 10h1v31h-1", "M50 48h1v5h-1", "M50 60h1v31h-1"]
    assert strokes.endswith("Z")
    assert sorted(strokes[:-1].split("Z")) == sorted(expected)
    assert window.remaining_hatch_strokes == 65_536 - 3


def test_hatch_clips_at_arc_extrema_and_shared_vertices():
    # A vertex on the scanline contributes one crossing. A tangent at
    # the top of the ring contributes no interval.
    edge = kos.Polyline(((0, 50), (50, 0), (100, 50), (50, 100), (0, 50)), True)
    assert hatch(pattern((edge,)), grid()) == "M0 50h101v1h-101Z"
    disk = (kos.Circle((50, 50), 40),)
    assert hatch(pattern(disk, y=90), grid()) == ""
    assert hatch(pattern(disk, y=10), grid()) == ""
    # Intersections at x=18 and 82 for the 24-32-40 triangle.
    assert hatch(pattern(disk, y=74), grid()) == "M18 26h65v1h-65Z"


def test_translated_oblique_hatch_does_not_mark_a_tangent():
    center = (1e6, -1e6)
    angle, radius = 0.1, 40.5
    fill = pattern((kos.Circle(center, radius),), angle=angle)
    dx, dy = 13.1, 6.5
    line = replace(fill.pattern_lines[0], base=(center[0] - dx, center[1] - dy))
    pen = HatchPen.create(grid(), fill, line)
    assert pen is not None
    level = math.cos(angle) * dy - math.sin(angle) * dx + radius
    assert list(pen.intervals(level, -100, 100)) == []
    # A nearby, genuinely intersecting row must still draw its short chord.
    (chord,) = pen.intervals(level - 1e-7, -100, 100)
    assert chord[1] - chord[0] == pytest.approx(
        2 * math.sqrt(radius**2 - (radius - 1e-7) ** 2), rel=1e-3
    )


def test_hatch_keeps_dash_lattice_and_separate_dot_renderer():
    disk = (kos.Circle((50, 50), 40),)
    fill = pattern(disk, dashes=(5, -15))
    assert hatch(fill, grid()) == "".join(f"M{x} 50h6v1h-6Z" for x in range(10, 91, 20))
    (line,) = fill.pattern_lines
    for dashes in ((0.01, -15), (5, -15, 0.0, -15)):
        assert HatchPen.create(grid(), fill, replace(line, dashes=dashes)) is None
    assert HatchPen.create(ViewerWindow.fit((101, 101), 100, 100), fill, line) is None


def test_hatch_limits_include_rows_with_multiple_intervals():
    fill = pattern((kos.Circle((50, 50), 40),), (kos.Circle((50, 50), 10),))
    window = grid()
    window.remaining_hatch_tests = 7
    assert hatch(fill, window) is None
    window = grid()
    window.remaining_hatch_strokes = 1
    assert hatch(fill, window) is None
    assert window.remaining_hatch_strokes == 0
    (line,) = fill.pattern_lines
    assert HatchPen.create(grid(), replace(fill, closed=False), line) is None
    huge = pattern((kos.Polyline(((0, 0), (1, 1)) * 300, True),))
    assert HatchPen.create(grid(), huge, line) is None


@pytest.mark.parametrize(
    "length,visible",
    [
        (10, [(0, 10)]),
        (12, [(0, 4), (8, 12)]),
        (22, [(0, 9), (13, 22)]),
        (24, [(0, 4), (8, 16), (20, 24)]),
        (34, [(0, 3), (7, 15), (19, 27), (31, 34)]),
    ],
)
def test_device_dash_run_is_centred_with_complete_endpoints(length, visible):
    from ezkosdic._preview_pen import hairline

    def mark(a, b):
        width = b - a + 1
        return f"M{a} 50h{width}v1h-{width}Z"

    start, end = (0, 50), (length, 50)
    dashed = (8, -4)
    forward = hairline(grid(), kos.Line(start, end), None, dashed)
    reverse = hairline(grid(), kos.Line(end, start), None, dashed)
    assert forward == ("".join(mark(*pair) for pair in visible), False)
    assert reverse == ("".join(mark(*pair) for pair in reversed(visible)), False)


def test_device_dashes_restart_at_vertices_and_bound_the_number_of_marks():
    from ezkosdic._preview_pen import hairline

    window = grid()
    poly = kos.Polyline(((0, 100), (12, 100), (12, 88)), False)
    window.remaining_dashes = 4
    path, _ = hairline(window, poly, None, (8, -4))
    assert path == "M0 0h5v1h-5ZM8 0h5v1h-5ZM12 0h1v5h-1ZM12 8h1v5h-1Z"
    assert window.remaining_dashes == 0
    assert hairline(window, poly, None, (8, -4)) is None
    for pattern in ((1e-9, -1e-9), (0.001, -10), (2, -1, 1, -1)):
        assert hairline(grid(), poly, None, pattern) is None


@pytest.mark.parametrize(
    ("values", "length", "spans"),
    [
        ((8, -2, 2, -2), 13, [(0, 13)]),
        ((8, -2, 2, -2), 34, [(0, 7), (9, 11), (13, 21), (23, 25), (27, 34)]),
        (
            (6, -2, 1, -1, 1, -2),
            26,
            [(0, 3), (5, 6), (7, 8), (10, 16), (18, 19), (20, 21), (23, 26)],
        ),
    ],
)
def test_chain_marks_keep_the_inner_gaps_and_equal_end_strokes(values, length, spans):
    from ezkosdic._preview_pen import _dash_spans, hairline

    assert _dash_spans(grid(), length, values) == spans
    window = grid()
    window.remaining_dashes = len(spans)
    line = kos.Line((0, 50), (length, 50))
    expected = "".join(f"M{a} 50h{b - a + 1}v1h{a - b - 1}Z" for a, b in spans)
    assert hairline(window, line, None, values) == (expected, False)
    if len(spans) > 1:
        assert window.remaining_dashes == 0
        assert hairline(window, line, None, values) is None


def test_integer_dash_count_with_inexact_decimal_period():
    from ezkosdic._preview_pen import _dash_spans

    window = ViewerWindow.preview((201, 201), 0, 100, 100, 100, centres=True)
    marks = _dash_spans(window, 8, (0.5, -0.125, 0.125, -0.05))
    assert len(marks) == 21
    assert marks[0] == (0, 0.25)
    assert marks[-1] == pytest.approx((7.75, 8.0))
    assert all(a < b < c < d for (a, b), (c, d) in pairwise(marks))


def test_dense_repeats_leave_dot_caps_to_the_svg_stroker():
    from ezkosdic._preview_pen import _dash_spans

    window = grid()
    count = window.remaining_dashes
    assert _dash_spans(window, 25, (0.2, -0.05, 0.05, -0.05)) == [(0, 25)]
    assert _dash_spans(window, 25, (0.2, -0.05, 1e-10, -0.05)) is None
    assert window.remaining_dashes == count


def test_straight_dots_keep_endpoints_and_closed_polygon_vertices():
    from ezkosdic._preview_pen import hairline

    dots = (1e-10, -10)
    line = kos.Line((0, 50), (34, 50))
    expected = "".join(f"M{x} 50h1v1h-1Z" for x in (0, 12, 22, 34))
    assert hairline(grid(), line, None, dots) == (expected, False)
    poly = kos.Polyline(((0, 50), (4, 50), (4, 54)), True)
    triangle = "M0 50h1v1h-1ZM4 50h1v1h-1ZM4 46h1v1h-1Z"
    assert hairline(grid(), poly, None, dots) == (triangle, False)
    assert hairline(grid(), replace(poly, closed=False), None, dots) is None
    assert hairline(grid(), poly, None, (1e-10, -5)) is None
    window = grid()
    window.remaining_dashes = 2
    assert hairline(window, poly, None, dots) is None
    assert hairline(window, kos.Line((0, 50), (4, 50)), None, dots) == (
        "M0 50h1v1h-1ZM4 50h1v1h-1Z",
        False,
    )
    assert window.remaining_dashes == 0


def test_open_dotted_arc_strokes_the_ends_and_centres_the_remaining_dots():
    from ezkosdic._preview_pen import _dash_spans

    marks = _dash_spans(grid(), 34, (1e-10, -10))
    assert len(marks) == 4
    for part, expected in zip(marks, [(0, 2), (12, 12), (22, 22), (32, 34)]):
        assert part == pytest.approx(expected)
    assert _dash_spans(grid(), 5, (1e-10, -10)) == [(0, 5)]


@pytest.mark.parametrize("sign", [-1, 1])
def test_dotted_full_turn_preserves_direction_and_marks_the_seam_once(sign):
    from ezkosdic._preview_pen import dashed_curve

    curve = kos.Arc((50, 50), 20, math.pi / 2, sign * math.tau)
    rim = [(50, 30), (50 - sign * 20, 50), (50, 70), (50 + sign * 20, 50)]
    expected = "".join(f"M{x} {y}h1v1h-1Z" for x, y in rim)
    window = grid()
    window.remaining_dashes = window.remaining_chords = 4
    assert dashed_curve(window, curve, (1e-10, -32), None) == (expected, False)
    assert window.remaining_chords == window.remaining_dashes == 0
    assert dashed_curve(window, curve, (1e-10, -32), None) is None


def test_dashed_turn_rescales_the_period_and_falls_back_as_a_whole():
    from ezkosdic._preview_pen import _dash_spans, dashed_curve

    assert _dash_spans(grid(), 100, (15, -9), closed=True) == [
        (0, 15.625),
        (25, 40.625),
        (50, 65.625),
        (75, 90.625),
    ]
    assert _dash_spans(grid(), 11, (15, -9), closed=True) == [(0, 11)]
    curve = kos.Circle((50, 50), 20)
    window = grid()
    window.remaining_chords = 2
    assert dashed_curve(window, curve, (15, -9), None) is None
    for values in ((5, -2, 2, -2), (1, -2), (3, 2), (0, -2), (1e-6, -1e-6)):
        assert dashed_curve(grid(), curve, values, None) is None
    assert dashed_curve(grid(), replace(curve, radius=1e6), (15, -9), None) is None


@pytest.mark.parametrize("sign", [-1, 1])
def test_device_dot_fills_only_the_inside_of_a_closed_disk(sign):
    from ezkosdic._preview_pen import round_mark

    center = (50, 50)
    arc = kos.Arc(center, 1.2, 0, sign * math.pi)
    other = replace(arc, start_angle=math.pi)
    disk = replace(pattern((arc, other)), pattern=None, pattern_lines=())
    circle = kos.Circle(center, arc.radius)
    expected = {f"M49 {v}h3v1h-3" for v in (49, 50, 51)}
    for boundary in ((arc, other), (circle,), (replace(arc, sweep=math.tau),)):
        area = replace(
            disk, loops=(tuple(kos.Segment(i, c) for i, c in enumerate(boundary)),)
        )
        marks = round_mark(grid(), area)
        assert marks and set(marks[:-1].split("Z")) == expected
    rim = round_mark(grid(), circle)
    assert rim.count("M") == 8
    assert "M50 50h1" not in rim


@pytest.mark.parametrize(
    "center,pixels",
    [
        ((50, 50), {"M50 50h1v1h-1"}),
        ((50.5, 50), {"M50 50h2v1h-2"}),
        ((50.5, 50.5), {"M50 49h2v1h-2", "M50 50h2v1h-2"}),
    ],
)
def test_subpixel_disk_can_straddle_a_corner(center, pixels):
    from ezkosdic._preview_pen import round_mark

    area = replace(pattern((kos.Circle(center, 0.2),)), pattern=None, pattern_lines=())
    marks = round_mark(grid(), area)
    assert marks and set(marks[:-1].split("Z")) == pixels


def test_device_mark_excludes_open_incomplete_or_unrelated_half_turns():
    from ezkosdic._preview_pen import round_mark

    a = kos.Arc((50, 50), 0.25, 0, math.pi)
    b = replace(a, start_angle=math.pi)
    for arcs in (
        (a,),
        (a, a),
        (a, replace(b, center=(51, 50))),
        (a, replace(b, radius=0.3)),
        (a, replace(b, sweep=-math.pi)),
        (a, b, a),
    ):
        area = replace(pattern(arcs), pattern=None, pattern_lines=())
        assert round_mark(grid(), area) is None
    patterned = pattern((a, b))
    area = replace(patterned, pattern=None, pattern_lines=())
    assert round_mark(grid(), patterned) is None
    assert round_mark(grid(), replace(area, loops=area.loops * 2)) is None
    assert round_mark(grid(), replace(area, closed=False)) is None
    assert round_mark(ViewerWindow.fit((101, 101), 100, 100), area) is None
    assert round_mark(grid(), kos.Circle((50, 50), 1.4)) is None


def test_geometric_band_keeps_both_sides_of_a_pixel_boundary():
    from ezkosdic._preview_pen import narrow_band

    edge = kos.Line((0, 50.5), (100, 50.5))
    path = narrow_band(grid(), edge, 0.5)
    assert set(path[:-1].split("Z")) == {"M0 49h101v1h-101", "M0 50h101v1h-101"}
    assert narrow_band(grid(), kos.Line((0, 50), (100, 50)), 0.5) == "M0 50h101v1h-101Z"
    assert narrow_band(grid(), edge, 1.01) is None
    assert narrow_band(grid(), edge, 0.0) is None
    assert narrow_band(grid(), kos.Line((0, 0), (1e40, 2)), 0.2) is None
    assert narrow_band(ViewerWindow.fit((101, 101), 100, 100), edge, 0.5) is None


def test_diagonal_band_fills_between_the_opposite_pixel_corners():
    from ezkosdic._preview_pen import narrow_band

    edge = kos.Line((0.5, 99.5), (5.5, 94.5))
    segment = narrow_band(grid(), edge, 0.5)
    assert segment.endswith("M1.5 0.5L6.5 5.5L5.5 6.5L0.5 1.5Z")
    points = (edge.start, edge.end, (10, 95))
    closed = kos.Polyline(points, True)
    explicit = kos.Polyline((*points, points[0]), False)
    assert narrow_band(grid(), closed, 0.5) == narrow_band(grid(), explicit, 0.5)


@pytest.mark.parametrize("sweep", [math.pi / 2, -math.pi / 2])
def test_rounded_band_has_a_bounded_number_of_vector_strips(sweep):
    from ezkosdic._preview_pen import narrow_band

    corner = kos.Arc((50, 50), 3, 0, sweep)
    path = narrow_band(grid(), corner, 0.5)
    assert 6 <= path.count("Z") <= 18
    assert narrow_band(grid(), replace(corner, radius=9), 0.5) is None
    assert narrow_band(grid(), replace(corner, radius=0.25), 0.5) is None
    assert narrow_band(grid(), replace(corner, sweep=math.tau), 0.5) is None


def test_quadrant_step_limits_keep_oversize_or_remote_arcs_analytic():
    from ezkosdic._preview_pen import circular_pen

    window = grid()
    circle = kos.Circle((50, 50), 55)
    window.remaining_chords = 55
    assert circular_pen(window, circle) is None
    assert window.remaining_chords == 55
    window.remaining_chords = 56
    assert circular_pen(window, circle).count("Z") == 56
    assert window.remaining_chords == 0
    assert circular_pen(grid(), kos.Circle((0, 0), 1e6)) is None
    assert circular_pen(grid(), kos.Circle((1e35, 0), 1.5)) is None
    assert circular_pen(grid(), kos.Circle((0, 0), 0.5)) is None
