"""Render a sheet in its own coordinates with exact viewport masks."""

from __future__ import annotations

import math
import re
from itertools import groupby, pairwise
from pathlib import PureWindowsPath
from xml.etree.ElementTree import Element, SubElement, tostring

from ._ir_geometry import _ellipse, _sample_spline
from .drawing import (
    XY,
    Arc,
    Bezier,
    Curve,
    Drawing,
    DrawingEntity,
    Ellipse,
    Fill,
    HatchLine,
    Line,
    Point,
    Polyline,
    Segment,
    Text,
)

_MM = {"mm": 1.0, "cm": 10.0, "m": 1e3, "km": 1e6, "um": 1e-3}


def _n(n: float) -> str:
    if not math.isfinite(n):
        raise ValueError("Non-finite SVG coordinate")
    return format(n, ".15g") if n else "0"


def _xy(p: XY) -> str:
    return f"{_n(p[0])} {_n(p[1])}"


def _safe(s: str) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "\ufffd", s)


def _color(name: str | None) -> str:
    if name and re.fullmatch(
        r"#[0-9a-fA-F]{6}|black|red|yellow|green|cyan|blue|magenta", name, re.IGNORECASE
    ):
        return name.lower()
    # KOSDIC white is the adaptive foreground on a white drawing sheet.
    return "#111111"


def _path(curve: Curve, move: bool = True) -> str:
    if isinstance(curve, (Line, Polyline)):
        pts = (curve.start, curve.end) if isinstance(curve, Line) else curve.points
        return ("M" + _xy(pts[0]) if move else "") + "".join(
            "L" + _xy(p) for p in pts[1:]
        )
    if isinstance(curve, Bezier):
        ctrl = curve.control_points
        head = "M" + _xy(ctrl[0]) if move else ""
        if len(ctrl) == curve.degree + 1 and curve.degree in (2, 3):
            return (
                head
                + ("Q" if curve.degree == 2 else "C")
                + " ".join(map(_xy, ctrl[1:]))
            )
        points = list(ctrl) if curve.degree == 1 else [*_sample_spline(curve), ctrl[-1]]
        return head + "".join("L" + _xy(p) for p in points[1:])
    if isinstance(curve, Ellipse):
        tr = _ellipse(curve)
        ux, uy = tr["major_axis"]
        rx = math.hypot(ux, uy)
        ry = rx * tr["ratio"]
        rotation = math.degrees(math.atan2(uy, ux))
        x, y = curve.axis_x, curve.axis_y
        start = curve.start_param
        sweep = curve.sweep
        forward = int(sweep * (x[0] * y[1] - x[1] * y[0]) > 0)
    else:
        rx = ry = curve.radius
        x, y = (rx, 0.0), (0.0, ry)
        rotation = 0.0
        start = curve.start_angle if isinstance(curve, Arc) else 0.0
        sweep = curve.sweep if isinstance(curve, Arc) else math.tau
        forward = int(sweep > 0)
    cx, cy = curve.center

    def at(t: float) -> str:
        return _xy(
            (
                cx + x[0] * math.cos(t) + y[0] * math.sin(t),
                cy + x[1] * math.cos(t) + y[1] * math.sin(t),
            )
        )

    parts = ["M" + at(start)] if move else []
    # SVG uses endpoint arcs. At nearly coincident endpoints a float32
    # renderer can choose the wrong centre, turning a tiny cut into a loop.
    # The chord error here is at most 1.25e-15 times the larger radius.
    if abs(sweep) <= 1e-7:
        return "".join(parts) + "L" + at(start + sweep)
    count = 2 if abs(sweep) >= math.tau - 1e-7 else 1
    for i in range(1, count + 1):
        large = int(abs(sweep) / count > math.pi)
        parts.append(
            f"A{_n(rx)} {_n(ry)} {_n(rotation)} {large} {forward} {at(start + i * sweep / count)}"
        )
    return "".join(parts)


def _loop(segments: tuple[Segment, ...]) -> str:
    return "".join(_path(s.geometry, i == 0) for i, s in enumerate(segments)) + "Z"


def _dashes(values: tuple[float, ...], width: float) -> dict[str, str]:
    if len(values) < 2:
        return {}
    attrs = {"stroke-dasharray": " ".join(_n(abs(v) or width) for v in values)}
    # Dot patterns can use a tiny positive length to represent a point.
    if any(0 < v < width * 0.05 for v in values[::2]):
        attrs["stroke-linecap"] = "round"
    return attrs


def _centered_dashes(length: float, dash: float, gap: float) -> dict[str, str]:
    """Start and end a straight segment with equally long visible strokes."""
    period = dash + gap
    if length < period:
        return {}
    remainder = length % period
    first = (dash + remainder) / 2
    if first > dash:
        if length < 2 * period:
            # A single centred gap between two extended end strokes.
            return {"stroke-dasharray": f"{_n(first)} {_n(gap)}"}
        # Fit one more gap if the end strokes would exceed a full dash.
        first -= period / 2
    return {
        "stroke-dasharray": f"{_n(dash)} {_n(gap)}",
        "stroke-dashoffset": _n(dash - first),
    }


def _dotted_line(g: Line, dash: float, gap: float) -> str | None:
    """Center the inner dots on a long segment, leaving room for its endpoints."""
    period = dash + gap
    length = math.dist(g.start, g.end)
    if length < 2 * period:
        return None

    def at(distance: float) -> str:
        t = distance / length
        x, y = g.start
        return _xy((x + (g.end[0] - x) * t, y + (g.end[1] - y) * t))

    first = period + (length % period - dash) / 2
    # Stop halfway through the gap after the final inner dot.
    return f"M{at(first)}L{at(length - first + gap / 2)}"


def _symbol_scales(drawing: Drawing) -> list[float]:
    """Accumulate symbol scales independently of sheet and camera zoom."""
    scales: list[float] = []
    for p in drawing.placements:
        a, b, c, d, _, _ = p.local
        parent = p.source.parent_placement
        # Use the area-equivalent scale for nonuniform and reflected insertions.
        factor = math.sqrt(abs(a * d - b * c))
        if parent is not None:
            factor *= scales[parent]
        scales.append(factor if factor > 0 and math.isfinite(factor) else 1.0)
    return scales


def _pattern(defs: Element, line: HatchLine, name: str, width: float) -> None:
    c, s = math.cos(line.angle), math.sin(line.angle)
    dx, dy = line.offset
    x, y = line.base
    pitch = abs(c * dy - s * dx)
    if pitch == 0:
        return
    # Keep both pattern axes in drawing units so round dot caps keep their size.
    matrix = (c, s, dx / pitch, dy / pitch, x - dx / 2, y - dy / 2)
    period = sum(abs(v) or width for v in line.dashes) or pitch
    pattern = SubElement(
        defs,
        "pattern",
        id=name,
        patternUnits="userSpaceOnUse",
        patternTransform="matrix(" + " ".join(map(_n, matrix)) + ")",
        width=_n(period),
        height=_n(pitch),
    )
    SubElement(
        pattern,
        "path",
        {
            "stroke-width": _n(line.width or width),
            **_dashes(line.dashes, width),
        },
        d=f"M0 {_n(pitch / 2)}H{_n(period)}",
        stroke=_color(line.color),
    )


def _text_advance(t: Text) -> float | None:
    """Estimate the SVG advance without changing the stored PLANAR_EXTENT."""
    if not t.extent or t.extent[0] <= 0:
        return None
    n = len(t.text)
    if n == 1 and (t.attribute or t.spacing):
        return None
    width = t.extent[0]
    # KOSCAD attributes can carry the width of the tag in place of
    # the shorter value. Estimate from the tag only for comparable
    # alphabets and when the width exceeds the value's character boxes.
    if (
        t.attribute
        and 1 < n < len(t.attribute.tag)
        and t.text.isascii()
        and t.attribute.tag.isascii()
    ):
        boxes = n * t.height * t.width_factor + (n - 1) * max(t.spacing or 0, 0)
        if width > boxes:
            return width * (n / len(t.attribute.tag))
    return width


def _text(group: Element, t: Text, color: str) -> None:
    # The page is y-up. Invert only the glyph's vertical coordinate.
    c, s = math.cos(t.rotation), math.sin(t.rotation)
    h = -1 if t.mirrored else 1
    slant = math.tan(t.slant)
    x, y = t.insert
    matrix = (c, s, h * s - c * slant, -h * c - s * slant, x, y)
    anchor = (
        "middle"
        if any(word in t.alignment for word in ("centre", "center"))
        else ("end" if t.alignment.endswith("right") else "start")
    )
    baseline = "alphabetic"
    if t.alignment.startswith(("top", "cap")):
        baseline = "text-before-edge"
    elif t.alignment.startswith(("middle", "half")):
        baseline = "central"
    elif t.alignment.startswith("bottom"):
        baseline = "text-after-edge"
    font = PureWindowsPath(t.font or "").stem
    font = re.sub(r"[^\w -]", "", font)
    fallback = "Noto Sans CJK KR, Malgun Gothic, Dotum, sans-serif"
    if not font or font.lower() in ("standard", "sans-serif", "default"):
        family = fallback
    else:
        family = f"{font}, {fallback}"
    attrs = {
        "fill": color,
        "stroke": "none",
        "font-size": _n(t.height),
        "text-anchor": anchor,
        "dominant-baseline": baseline,
        "font-family": _safe(family),
        "transform": "matrix(" + " ".join(map(_n, matrix)) + ")",
        "{http://www.w3.org/XML/1998/namespace}space": "preserve",
    }
    # Latin CAD labels specify the height of the capitals. Keep the
    # browser's font metrics in a stable range even on sub-mm sheets.
    scale = 1.0
    if (
        t.path == "right"
        and t.text.isascii()
        and t.text.isprintable()
        and any(ch.isalnum() for ch in t.text)
        and t.height / 100 > 0
    ):
        scale = t.height / 100
        attrs["font-size"] = "100"
        attrs["style"] = "font-size-adjust:cap-height 1"
        attrs["transform"] += f" scale({_n(scale)})"
        if baseline in ("central", "text-before-edge"):
            attrs["dominant-baseline"] = "alphabetic"
            attrs["y"] = "50" if baseline == "central" else "100"
    if t.spacing and len(t.text) > 1:
        spacing = _n(t.spacing / scale)
        if (
            t.attribute
            and t.text.isascii()
            and t.text.isprintable()
            and t.path == "right"
        ):
            # The gap is between characters. CSS letter-spacing also
            # adds a trailing gap and shifts centred or right-aligned text.
            attrs["dx"] = "0" + (" " + spacing) * (len(t.text) - 1)
        else:
            attrs["letter-spacing"] = spacing
    advance = _text_advance(t)
    if advance is not None:
        attrs.update(textLength=_n(advance / scale), lengthAdjust="spacingAndGlyphs")
    elif t.width_factor != 1:
        attrs["transform"] += f" scale({_n(t.width_factor)} 1)"
    if t.path in ("up", "down"):
        attrs["writing-mode"] = "vertical-rl"
        if t.path == "up":
            attrs["transform"] += " rotate(180)"
    elif t.path == "left":
        attrs["direction"] = "rtl"
    node = SubElement(group, "text", attrs)
    lines = _safe(t.text).splitlines()
    if len(lines) <= 1:
        node.text = _safe(t.text)
    else:
        for i, value in enumerate(lines):
            SubElement(node, "tspan", x="0", dy="1.2em" if i else "0").text = value


def _draw(
    group: Element,
    item: DrawingEntity,
    defs: Element,
    base_width: float,
    index: int,
    symbol_scale: float,
) -> None:
    s = item.style
    g = item.geometry
    color = _color(s.color)
    width = base_width
    if s.line_width is not None and s.line_width > 0:
        width = s.line_width
        if "LINE_THICKNESS" not in s.by_layer:
            width *= symbol_scale
    attrs = {"data-entity": str(item.entity_id), "data-layer": _safe(item.source.layer)}
    if item.source.callout_id is not None:
        attrs.update(
            {
                "data-callout": str(item.source.callout_id),
                "data-role": item.source.role or "",
            }
        )
    if isinstance(g, Text):
        _text(SubElement(group, "g", attrs), g, color)
    elif isinstance(g, Point):
        SubElement(
            group,
            "circle",
            attrs,
            cx=_n(g.position[0]),
            cy=_n(g.position[1]),
            r=_n(width / 2),
            fill=color,
        )
    elif isinstance(g, Fill):
        if not g.closed or (not g.solid and not g.pattern_lines):
            for loop in g.loops:
                for part in loop:
                    SubElement(
                        group,
                        "path",
                        attrs,
                        d=_path(part.geometry),
                        stroke=color,
                        fill="none",
                        **{"stroke-width": _n(width)},
                    )
            return
        path = "".join(_loop(loop) for loop in g.loops)
        attrs["fill-rule"] = "evenodd"
        if g.solid:
            SubElement(group, "path", attrs, d=path, fill=color)
        for j, line in enumerate(g.pattern_lines):
            name = f"pat{index}-{j}"
            _pattern(defs, line, name, width)
            SubElement(group, "path", attrs, d=path, fill=f"url(#{name})")
    else:
        blanked = item.source.approximation == "Blanked terminator drawn as an outline"
        close = isinstance(g, Polyline) and g.closed
        # A zero line weight denotes a hairline. Non-scaling stroke would
        # also change dash lengths from drawing units to screen pixels.
        if not s.dashes and (s.line_width or 0) <= 0:
            attrs["vector-effect"] = "non-scaling-stroke"
            width = 1.0
        if (
            isinstance(g, (Line, Polyline))
            and not blanked
            and len(s.dashes) == 2
            and s.dashes[0] >= -s.dashes[1] > 0
        ):
            # Reset simple dash patterns at each vertex, before viewport clipping.
            points = (g.start, g.end) if isinstance(g, Line) else g.points
            if close and points[-1] != points[0]:
                points = (*points, points[0])
            for p, q in pairwise(points):
                SubElement(
                    group,
                    "path",
                    attrs,
                    d=f"M{_xy(p)}L{_xy(q)}",
                    stroke=color,
                    fill="none",
                    **{"stroke-width": _n(width)},
                    **_centered_dashes(math.dist(p, q), s.dashes[0], -s.dashes[1]),
                )
            return
        path = _path(g) + ("Z" if close else "")
        dashes = _dashes(s.dashes, width)
        if (
            isinstance(g, Line)
            and len(s.dashes) == 2
            and s.dashes[1] < 0
            and "stroke-linecap" in dashes
        ):
            inner = _dotted_line(g, s.dashes[0], -s.dashes[1])
            if inner:
                SubElement(
                    group,
                    "path",
                    attrs,
                    d=f"M{_xy(g.start)}h0M{_xy(g.end)}h0",
                    stroke=color,
                    fill="none",
                    **{"stroke-width": _n(width), "stroke-linecap": "round"},
                )
                path = inner
        SubElement(
            group,
            "path",
            attrs,
            d=path,
            stroke=color,
            fill="white" if blanked else "none",
            **{"stroke-width": _n(width)},
            **dashes,
        )


def _screen_hairlines(defs: Element, paper: Element, w: float, h: float) -> None:
    """Keep fine solid strokes legible at thumbnail sizes without changing print weights."""
    widths = {
        p.attrib["stroke-width"]
        for p in paper.iter("path")
        if "stroke-width" in p.attrib
        and "stroke-dasharray" not in p.attrib
        and "vector-effect" not in p.attrib
    }
    rules = []
    for width in sorted(widths):
        # Screen strokes below 1/8 CSS pixel can rasterize to pure white.
        if float(width) <= 0:
            continue
        x, y = w / (8 * float(width)), h / (8 * float(width))
        if not math.isfinite(x + y):
            continue
        rules.append(
            f"@media screen and (max-width:{_n(x)}px),screen and (max-height:{_n(y)}px){{"
            f'svg[viewBox="0 0 {_n(w)} {_n(h)}"] path[data-entity][stroke-width="{width}"]'
            ":not([stroke-dasharray]):not([vector-effect]){vector-effect:non-scaling-stroke;stroke-width:1px}}"
        )
    if rules:
        SubElement(defs, "style").text = "\n".join(rules)


def _line_sheet_scale(drawing: Drawing, w: float, h: float) -> float:
    # Some symbols have no transverse extent except for floating point
    # roundoff. Both the SVG viewport and a coincident clip polygon can
    # collapse to zero pixels. Only a fully contained hairline sheet can
    # safely omit this otherwise redundant mask.
    short, long = sorted((w, h))
    if (
        not drawing.entities
        or short >= 1
        or short > long * 1e-12
        or not math.isfinite(long / short)
    ):
        return 1.0
    corners = ((0.0, 0.0), (w, 0.0), (w, h), (0.0, h))
    if any(
        v.boundary or (v.window_clip and v.window != corners) for v in drawing.views
    ):
        return 1.0
    for e in drawing.entities:
        g = e.geometry
        if not isinstance(g, Line) or e.style.line_width or e.style.dashes:
            return 1.0
        if not all(0 <= x <= w and 0 <= y <= h for x, y in (g.start, g.end)):
            return 1.0
    factor = 1 / short
    return factor if math.isfinite(factor) and math.isfinite(factor * long) else 1.0


def render(drawing: Drawing, *, clip: bool = True) -> str:
    if len(drawing.sheets) != 1 or drawing.space != "paper":
        raise ValueError("Select one sheet for SVG output")
    sheet = drawing.sheets[0]
    if not sheet.size or min(sheet.size) <= 0:
        raise ValueError("SVG requires a positive sheet size")
    w, h = sheet.size
    unit_scale = _line_sheet_scale(drawing, w, h)
    scale = _MM.get(sheet.unit or "")
    suffix = "mm" if scale else ""
    root = Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width=_n(w * (scale or 1)) + suffix,
        height=_n(h * (scale or 1)) + suffix,
        viewBox=f"0 0 {_n(w * unit_scale)} {_n(h * unit_scale)}",
        overflow="hidden",
    )
    SubElement(root, "title").text = _safe(
        sheet.name or sheet.number or f"Sheet {sheet.id}"
    )
    defs = SubElement(root, "defs")
    # Preserve the physical size for print while making sub-pixel symbols
    # visible when the SVG is opened in its own browser window.
    if scale and min(w, h) * scale < 25.4 / 96:
        SubElement(
            defs, "style"
        ).text = "@media screen{svg:root{width:100%;height:100%}}"
    SubElement(root, "rect", width="100%", height="100%", fill="white")
    paper = SubElement(
        root,
        "g",
        {"stroke-linejoin": "round"},
        transform=f"translate(0 {_n(h)}) scale(1 -1)",
    )
    if unit_scale != 1:
        paper.set("transform", f"scale({_n(unit_scale)}) " + paper.attrib["transform"])
    masks: dict[int, list[str]] = {}
    if clip and unit_scale == 1:
        for i, v in enumerate(drawing.views):
            names = []
            if v.window_clip and v.window:
                names.append(f"window{i}")
                parent = SubElement(
                    defs, "clipPath", id=names[-1], clipPathUnits="userSpaceOnUse"
                )
                SubElement(parent, "polygon", points=" ".join(map(_xy, v.window)))
            if v.boundary:
                names.append(f"shape{i}")
                parent = SubElement(
                    defs, "clipPath", id=names[-1], clipPathUnits="userSpaceOnUse"
                )
                SubElement(
                    parent, "path", {"clip-rule": "evenodd"}, d=_loop(v.boundary)
                )
            masks[i] = names
    scales = _symbol_scales(drawing)
    base_width = math.hypot(w, h) * 0.0015
    index = 0
    for key, items in groupby(drawing.entities, lambda e: e.source.view_index):
        if key is None:
            group = SubElement(paper, "g", {"data-sheet": str(sheet.id)})
        else:
            v = drawing.views[key]
            group = SubElement(
                paper, "g", {"data-view": str(v.id), "data-mapping": str(v.mapping_id)}
            )
            for name in masks.get(key, []):
                group = SubElement(group, "g", {"clip-path": f"url(#{name})"})
        for item in items:
            placement = item.source.parent_placement
            factor = scales[placement] if placement is not None else 1.0
            _draw(group, item, defs, base_width, index, factor)
            index += 1
    _screen_hairlines(defs, paper, w, h)
    return tostring(root, encoding="unicode") + "\n"
