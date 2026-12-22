"""Render a sheet in its own coordinates with exact viewport masks."""

from __future__ import annotations

import math
import re
from itertools import groupby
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
    count = 2 if abs(sweep) >= math.tau - 1e-12 else 1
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
    return {"stroke-dasharray": " ".join(_n(abs(v) or width) for v in values)}


def _pattern(defs: Element, line: HatchLine, name: str, width: float) -> None:
    c, s = math.cos(line.angle), math.sin(line.angle)
    dx, dy = line.offset
    x, y = line.base
    pitch = abs(c * dy - s * dx)
    if pitch == 0:
        return
    matrix = (c, s, dx, dy, x - dx / 2, y - dy / 2)
    period = sum(abs(v) or width for v in line.dashes) or pitch
    pattern = SubElement(
        defs,
        "pattern",
        id=name,
        patternUnits="userSpaceOnUse",
        patternTransform="matrix(" + " ".join(map(_n, matrix)) + ")",
        width=_n(period),
        height="1",
    )
    SubElement(
        pattern,
        "path",
        {
            "stroke-width": _n((line.width or width) / pitch),
            **_dashes(line.dashes, width),
        },
        d=f"M0 0.5H{_n(period)}",
        stroke=_color(line.color),
    )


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
    if t.spacing:
        attrs["letter-spacing"] = _n(t.spacing)
    if t.extent and t.extent[0] > 0:
        attrs.update(textLength=_n(t.extent[0]), lengthAdjust="spacingAndGlyphs")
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
    group: Element, item: DrawingEntity, defs: Element, base_width: float, index: int
) -> None:
    s = item.style
    g = item.geometry
    color = _color(s.color)
    width = s.line_width or base_width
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
        SubElement(
            group,
            "path",
            attrs,
            d=_path(g) + ("Z" if close else ""),
            stroke=color,
            fill="white" if blanked else "none",
            **{"stroke-width": _n(width)},
            **_dashes(s.dashes, width),
        )


def render(drawing: Drawing, *, clip: bool = True) -> str:
    if len(drawing.sheets) != 1 or drawing.space != "paper":
        raise ValueError("Select one sheet for SVG output")
    sheet = drawing.sheets[0]
    if not sheet.size or min(sheet.size) <= 0:
        raise ValueError("SVG requires a positive sheet size")
    w, h = sheet.size
    scale = _MM.get(sheet.unit or "")
    suffix = "mm" if scale else ""
    root = Element(
        "svg",
        xmlns="http://www.w3.org/2000/svg",
        width=_n(w * (scale or 1)) + suffix,
        height=_n(h * (scale or 1)) + suffix,
        viewBox=f"0 0 {_n(w)} {_n(h)}",
        overflow="hidden",
    )
    SubElement(root, "title").text = _safe(
        sheet.name or sheet.number or f"Sheet {sheet.id}"
    )
    defs = SubElement(root, "defs")
    SubElement(root, "rect", width="100%", height="100%", fill="white")
    paper = SubElement(
        root,
        "g",
        {"stroke-linejoin": "round"},
        transform=f"translate(0 {_n(h)}) scale(1 -1)",
    )
    masks: dict[int, list[str]] = {}
    if clip:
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
            _draw(group, item, defs, min(w, h) * 0.001, index)
            index += 1
    return tostring(root, encoding="unicode") + "\n"
