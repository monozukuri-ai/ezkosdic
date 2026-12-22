"""Live text, legacy symbol spacing and optional stroke glyphs for SVG."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping
from pathlib import PureWindowsPath
from xml.etree.ElementTree import Element, SubElement

from ._fonts import font_map_keys, substitute, svg_family
from ._shx import Glyph, ShxFonts, StrokeFonts
from ._svg_common import _n, _safe
from .drawing import Text

# A small allowance for the side bearings around the ink of a Dotum
# character. Keep narrow punctuation and stems at their natural width.
_CELL_ADVANCE = 1.05
_NARROW = " Iil.:|"
_CELL_TEXT = re.compile(r"[ -~\u3000-\u303f\u3400-\u9fff\uac00-\ud7a3\uff01-\uffef]+")
_X_ANCHOR = {"start": 0.0, "middle": 0.5, "end": 1.0}
_Y_ANCHOR = {"central": 0.5, "text-before-edge": 1.0}


def _single_line(text: str) -> bool:
    # isprintable() rejects ideographic and non-breaking spaces.
    return all(ch.isprintable() or unicodedata.category(ch) == "Zs" for ch in text)


def _columns(value: str) -> int:
    """Count half-width cells without adding columns for combining marks."""
    return sum(
        2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        for ch in value
        if unicodedata.category(ch)[0] not in "MC"
    )


def _symbol_pitch(t: Text) -> float | None:
    # The KOSCAD 1.1 library records the same gap for Dotum even when
    # PLANAR_EXTENT measures the attribute tag instead of its displayed value.
    # The observed full-width pitch already includes that gap. Do not apply
    # it again as tracking or generalize this convention to arbitrary styles.
    width = t.height * t.width_factor
    if (
        t.path == "right"
        and t.spacing
        and t.text
        and PureWindowsPath(t.font or "").name.casefold() == "dotum.ttf"
        and math.isclose(t.spacing, 0.3332 * width, rel_tol=1e-6)
        and _CELL_TEXT.fullmatch(t.text)
    ):
        return (width + t.spacing) / 2
    return None


def _text_advance(t: Text) -> float | None:
    """Estimate the SVG advance without changing the stored PLANAR_EXTENT."""
    if t.path in ("up", "down"):
        return t.extent[1] if t.extent and t.extent[1] > t.height else None
    if not t.extent or t.extent[0] <= 0:
        return None
    n = len(t.text)
    if n == 1 and (t.attribute or t.spacing):
        return None
    width = t.extent[0]
    if t.attribute:
        value, tag = _columns(t.text), _columns(t.attribute.tag)
        boxes = n * t.height * t.width_factor + (n - 1) * max(t.spacing or 0, 0)
        if 0 < value < tag and width > boxes:
            return width * (value / tag)
    return width


def _symbol_cells(group: Element, t: Text, attrs: dict[str, str], pitch: float) -> None:
    n = len(t.text)
    anchor = _X_ANCHOR[attrs["text-anchor"]]
    attrs["text-anchor"] = "middle"
    if t.width_factor != 1:
        attrs["transform"] += f" scale({_n(t.width_factor)} 1)"
        pitch /= t.width_factor
    # Some renderers only honour textLength on <text>, ignoring spans.
    # Supply the total glyph advance too. Positions remain absolute and
    # the narrow punctuation and stems occupy half a cell of that advance.
    attrs["textLength"] = _n(pitch * sum(0.5 if ch in _NARROW else 1 for ch in t.text))
    attrs["lengthAdjust"] = "spacingAndGlyphs"
    node = SubElement(group, "text", attrs)
    for i, ch in enumerate(t.text):
        span = SubElement(node, "tspan", x=_n((i + 0.5 - anchor * n) * pitch))
        if ch not in _NARROW:
            span.set("textLength", _n(_CELL_ADVANCE * pitch))
            span.set("lengthAdjust", "spacingAndGlyphs")
        span.text = ch


def _vertical_cells(group: Element, t: Text, attrs: dict[str, str]) -> None:
    # An explicit list of centres keeps the glyphs upright in both writing
    # directions. A rotated run would turn Korean characters upside down.
    n = len(t.text)
    step = t.height + (t.spacing or 0.0)
    if n > 1 and t.extent and t.extent[1] > t.height:
        step = (t.extent[1] - t.height) / (n - 1)
    scale = t.height / 100
    step /= scale
    ax = _X_ANCHOR[attrs["text-anchor"]]
    ay = _Y_ANCHOR.get(attrs["dominant-baseline"], 0.0)
    first = 50 - (1 - ay) * (100 + (n - 1) * step)
    indices = range(n) if t.path == "down" else reversed(range(n))
    attrs["x"] = _n(100 * (0.5 - ax))
    attrs["y"] = " ".join(_n(first + i * step) for i in indices)
    attrs["font-size"] = "100"
    attrs["text-rendering"] = "geometricPrecision"
    attrs["text-anchor"] = "middle"
    attrs["dominant-baseline"] = "central"
    attrs["transform"] += f" scale({_n(scale * t.width_factor)} {_n(scale)})"
    SubElement(group, "text", attrs).text = t.text


def _box_shear(t: Text) -> float:
    """Contribution of the source box slant after insertion and scaling."""
    if not t.box_slant:
        return 0.0
    a, b, c, d, _, _ = t.transform
    sx = math.hypot(a, b)
    sy = abs((a / sx) * d - (b / sx) * c)
    return math.tan(t.box_slant) * (sx / sy)


def _text_frame(t: Text, shear: float) -> str:
    # The page is y-up. Invert only the glyph's vertical coordinate.
    c, s = math.cos(t.rotation), math.sin(t.rotation)
    h = -1 if t.mirrored else 1
    matrix = (c, s, h * s - c * shear, -h * c - s * shear, *t.insert)
    return "matrix(" + " ".join(map(_n, matrix)) + ")"


def _viewer_text(group: Element, t: Text, attrs: dict[str, str]) -> None:
    # KOSDIC Viewer 1.3.001, TrueType mode. In controlled sheets, the em
    # spanned 1.4 box heights. The top edge was 1.2 heights above the
    # baseline anchor. Neither PLANAR_EXTENT nor the gap changed the run.
    scale = t.height / 100
    attrs["font-size"] = "140"
    attrs["text-rendering"] = "geometricPrecision"
    attrs["y"] = {"central": "-70", "text-before-edge": "0"}.get(
        attrs["dominant-baseline"], "-120"
    )
    attrs["dominant-baseline"] = "text-before-edge"
    # Browsers anchor on the advance. The viewer aligns on the last
    # drawn edge. Estimate the final side bearing in hundredths of a box.
    last = t.text[-1]
    if not last.isspace():
        bearing = 12 if unicodedata.east_asian_width(last) in ("W", "F") else 7
        attrs["x"] = _n(bearing * _X_ANCHOR[attrs["text-anchor"]])
    if t.box_slant:
        # Apply the character shear before width scaling, keeping the
        # parent's shear and distinguishing label flips from INSERT flips.
        flip = t.mirror_direction in ((1.0, 0.0), (0.0, 1.0))
        slope = math.tan(t.box_slant) * t.width_factor
        shear = math.tan(t.slant) - _box_shear(t) + (-slope if flip else slope)
        attrs["transform"] = _text_frame(t, shear)
    attrs["transform"] += f" scale({_n(t.width_factor * scale)} {_n(scale)})"
    SubElement(group, "text", attrs).text = t.text


class Lettering:
    def __init__(
        self,
        defs: Element,
        version: str | None,
        font_map: Mapping[str, str] | None,
        shx_fonts: ShxFonts,
        viewer_text: bool,
    ) -> None:
        self.defs = defs
        self.fonts = font_map_keys(font_map)
        self.viewer_text = viewer_text
        self.legacy = version == "1.1"
        self.stroke_fonts = StrokeFonts(shx_fonts) if shx_fonts else None
        self.defined: set[str] = set()

    def _define(self, char: str, glyph: Glyph, stacked: bool) -> str:
        name = f"glyph-{ord(char):X}" + ("-v" if stacked else "")
        if name in self.defined:
            return name
        if not self.defined:
            # Match the viewer's hairline on screen. Print and static
            # readers keep the proportional stroke width of the label.
            SubElement(self.defs, "style").text = (
                "@media screen{@supports (vector-effect:non-scaling-stroke){"
                ".kosdic-glyph{vector-effect:non-scaling-stroke;stroke-width:1}}}"
            )
        SubElement(self.defs, "path", {"class": "kosdic-glyph"}, id=name, d=glyph.path)
        self.defined.add(name)
        return name

    def strokes(
        self,
        group: Element,
        t: Text,
        color: str,
        transform: str,
        anchor: str,
        baseline: str,
    ) -> bool:
        if (
            self.stroke_fonts is None
            or t.path not in ("right", "down", "left", "up")
            or not t.text.strip()
        ):
            return False
        stacked = t.path in ("down", "up")
        # SHX has independent glyphs. Lay them out from the left or top
        # while retaining the logical order in the accessible label.
        chars = t.text[::-1] if t.path in ("left", "up") else t.text
        # Align after applying the character's own slant, then place the
        # entire line through the insertion transform (which can also shear).
        shear = _box_shear(t) / t.width_factor
        # Preserve the complete label as live text if a glyph is missing.
        glyphs = []
        for i, ch in enumerate(chars):
            last_shear = shear if i == len(chars) - 1 and not stacked else 0.0
            glyph = self.stroke_fonts.get(ch, last_shear, stacked=stacked)
            if glyph is None or (not glyph.path and not ch.isspace()):
                return False
            glyphs.append(glyph)

        # The viewer excludes the final pen-up advance from alignment.
        # Positions and glyphs use cap-height units.
        length = sum(g.advance for g in glyphs[:-1]) + glyphs[-1].ink_end
        ax = _X_ANCHOR[anchor]
        ay = _Y_ANCHOR.get(baseline, 0.0)
        if stacked:
            # A vertical KOSDIC glyph starts at the top centre of its cell.
            x, y = 0.5 - ax, (1 - ay) * length
        else:
            x, y = -ax * length, -ay
        x -= y * shear
        attrs = {
            "role": "img",
            "aria-label": _safe(t.text),
            "stroke": color,
            "fill": "none",
            "stroke-width": "0.032",
            "stroke-linecap": "round",
            "transform": f"{transform} scale({_n(t.height * t.width_factor)} {_n(-t.height)})",
        }
        label = SubElement(group, "g", attrs)
        SubElement(label, "title").text = _safe(t.text)
        for ch, glyph in zip(chars, glyphs):
            if glyph.path:
                name = self._define(ch, glyph, stacked)
                # SVG <use> x/y can round before scaling on small sheets.
                SubElement(
                    label,
                    "use",
                    {
                        "xlink:href": f"#{name}",
                        "transform": f"translate({_n(x)} {_n(y)})",
                    },
                )
            if stacked:
                y -= glyph.advance
            else:
                x += glyph.advance
        return True


def draw_text(group: Element, t: Text, color: str, lettering: Lettering) -> None:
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
    override = substitute(t.font, lettering.fonts)
    transform = _text_frame(t, math.tan(t.slant))
    if not override and lettering.strokes(group, t, color, transform, anchor, baseline):
        return
    attrs = {
        "fill": color,
        "stroke": "none",
        "font-size": _n(t.height),
        "text-anchor": anchor,
        "dominant-baseline": baseline,
        "font-family": svg_family(override or t.font, explicit=bool(override)),
        "transform": transform,
        "{http://www.w3.org/XML/1998/namespace}space": "preserve",
    }
    if t.path in ("up", "down"):
        attrs["writing-mode"] = "vertical-rl"
        attrs["style"] = "text-orientation:upright"
        # Never index into a complex shaping cluster or a surrogate pair.
        if _CELL_TEXT.fullmatch(t.text) and t.height / 100 > 0:
            _vertical_cells(group, t, attrs)
            return
    elif t.path == "left":
        attrs["direction"] = "rtl"
        if _CELL_TEXT.fullmatch(t.text):
            attrs["unicode-bidi"] = "bidi-override"
        attrs["text-anchor"] = {"start": "end", "end": "start"}.get(anchor, anchor)
    # Use a single cap-height coordinate system for Latin and Korean,
    # including mixed labels. Avoid browser rounding on sub-mm sheets.
    horizontal = t.path in ("right", "left") and _single_line(t.text)
    scale = 1.0
    if horizontal and t.height / 100 > 0:
        if lettering.viewer_text and t.path == "right" and t.text:
            _viewer_text(group, t, attrs)
            return
        scale = t.height / 100
        attrs["font-size"] = "100"
        attrs["text-rendering"] = "geometricPrecision"
        attrs["style"] = "font-size-adjust:cap-height 1"
        attrs["transform"] += f" scale({_n(scale)})"
        if baseline in ("central", "text-before-edge"):
            attrs["dominant-baseline"] = "alphabetic"
            attrs["y"] = "50" if baseline == "central" else "100"
    pitch = _symbol_pitch(t) if lettering.legacy else None
    advance = _text_advance(t)
    omit_last_gap = False
    if pitch is not None:
        if not override:
            attrs["font-weight"] = "300"
        # Short Latin symbol names use half-width cells. Keep the same
        # pitch for I and M, without stretching I or crowding M against
        # its neighbour. Leave mapped fonts and full words as a single run.
        if not override and t.text.isascii() and 1 < len(t.text) <= 64:
            _symbol_cells(group, t, attrs, pitch / scale)
            return
        if len(t.text) > 1 or not t.text.isascii():
            advance = pitch * _columns(t.text)
        elif t.attribute and not override and t.text not in _NARROW:
            # Single values share the advance of a glyph in a longer label.
            advance = _CELL_ADVANCE * pitch
    elif t.spacing and len(t.text) > 1:
        # Firefox adds dx offsets outside textLength while Chromium includes
        # them. Both include letter-spacing, even after the final glyph.
        # Reset that final gap without splitting complex character sequences.
        attrs["letter-spacing"] = _n(t.spacing / scale)
        omit_last_gap = horizontal and all(
            ord(ch) <= 0xFFFF and not unicodedata.category(ch).startswith("M")
            for ch in t.text
        )
    if advance is not None:
        attrs.update(textLength=_n(advance / scale), lengthAdjust="spacingAndGlyphs")
    elif t.width_factor != 1:
        attrs["transform"] += f" scale({_n(t.width_factor)} 1)"
    node = SubElement(group, "text", attrs)
    lines = _safe(t.text).splitlines()
    if omit_last_gap:
        node.text = t.text[:-1]
        SubElement(node, "tspan", {"letter-spacing": "0"}).text = t.text[-1]
    elif len(lines) <= 1:
        node.text = _safe(t.text)
    else:
        for i, value in enumerate(lines):
            SubElement(node, "tspan", x="0", dy="1.2em" if i else "0").text = value
