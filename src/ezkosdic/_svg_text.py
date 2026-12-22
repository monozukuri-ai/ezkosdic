"""Live text, legacy symbol spacing and optional stroke glyphs for SVG."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping
from pathlib import PureWindowsPath
from xml.etree.ElementTree import Element, SubElement

from ._fonts import font_map_keys, substitute, svg_family
from ._outline import VIEWER_EM, OutlineFont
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
_DRAFTING_STYLES = {"GTXT", "WGTXT", "STXT", "WSTXT", "MMTXT", "LANETEXT"}
_TABLE_STYLES = {"STXT", "WSTXT"}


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
        and all(_columns(ch) for ch in t.text)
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


def _symbol_cells(
    group: Element,
    t: Text,
    attrs: dict[str, str],
    pitch: float,
    *,
    anchor_scale: float = 1.0,
) -> None:
    columns = [_columns(ch) for ch in t.text]
    anchor = _X_ANCHOR[attrs["text-anchor"]] * anchor_scale
    attrs["text-anchor"] = "middle"
    if t.width_factor != 1:
        attrs["transform"] += f" scale({_n(t.width_factor)} 1)"
        pitch /= t.width_factor
    # Some renderers only honour textLength on <text>, ignoring spans.
    # Supply the total glyph advance too. Positions remain absolute and
    # the narrow punctuation and stems occupy half a cell of that advance.
    advance = sum(0.5 if ch in _NARROW else n for ch, n in zip(t.text, columns))
    attrs["textLength"] = _n(pitch * advance)
    attrs["lengthAdjust"] = "spacingAndGlyphs"
    node = SubElement(group, "text", attrs)
    left = -anchor * sum(columns)
    for ch, n in zip(t.text, columns):
        span = SubElement(node, "tspan", x=_n((left + n / 2) * pitch))
        if ch not in _NARROW:
            span.set("textLength", _n(_CELL_ADVANCE * pitch * n))
            span.set("lengthAdjust", "spacingAndGlyphs")
        span.text = ch
        left += n


def _drafting_advances(t: Text) -> list[float] | None:
    """Estimate short KOSCAD drafting labels in cap-height units."""
    # These 1.1 library styles have the same Dotum gap as the other
    # symbols. Their previews use a thin stroke and a wider pitch based
    # on height, even when the stored BOX_WIDTH is compressed. Restrict
    # this estimate to short labels, road markings and Latin field names.
    # Numbered balloons in the GENERAL style share the drafting pitch.
    # Limit this convention to numeric attribute values.
    number = (
        t.style_name == "GENERAL"
        and t.attribute is not None
        and t.text.isascii()
        and t.text.isdigit()
    )
    if (
        t.font != "dotum.ttf"
        or (t.style_name not in _DRAFTING_STYLES and not number)
        or _columns(t.text) > 12
        or (
            t.attribute and not t.attribute.tag.isascii() and t.style_name != "LANETEXT"
        )
    ):
        return None
    # On a 21-unit cap the observed pitch is about 20 units for a
    # digit, 28 for a full-width character and 10 for a decimal point.
    # In compressed table rows the captions (e.g. "BR=") use the
    # horizontal scale. The attribute value has full-size digit cells.
    factor = (
        t.width_factor
        if t.style_name in _TABLE_STYLES and not t.attribute and t.text.endswith("=")
        else 1.0
    )
    return [
        (10 if c in ".,:" else 12 if c == " " else 20 if c.isascii() else 28)
        * factor
        / 21
        for c in t.text
    ]


def _drafting_length(t: Text, extent: float) -> float:
    """The attribute's anchor is measured before expanding its cells."""
    if t.attribute and t.style_name in _TABLE_STYLES:
        extent *= t.width_factor
    return extent


def _preview_grid(t: Text) -> tuple[float, float]:
    """Separate the rendered cell pitch and the scale used for alignment."""
    if t.font != "dotum.ttf" or len(t.text) < 2:
        return 1.0, 1.0
    # Compressed symbol identifiers and sign measurements behave like
    # table values. Route numbers and place names retain their box width.
    if (
        t.attribute
        and t.width_factor < 1
        and (
            t.style_name == "SYMBTEXT"
            or (
                t.style_name == "SIGNTXT"
                and t.text.isascii()
                and len(t.text) > 3
                and t.text[0].isdigit()
            )
        )
    ):
        return 1 / t.width_factor, t.width_factor
    # Short, centred HS abbreviations use wider cells for anchoring than
    # for the letter strokes. Keep this observed offset local to previews.
    if (
        t.style_name == "HS"
        and t.alignment == "middleline centre"
        and not t.attribute
        and len(t.text) <= 4
        and t.text.isascii()
        and t.text.isalpha()
        and t.text.isupper()
    ):
        return 1.0, 1.3
    return 1.0, 1.0


def _preview_label(
    group: Element, t: Text, attrs: dict[str, str], pixel: float, pitch: float
) -> bool:
    """Position a live KOSCAD 1.1 symbol on the saved thumbnail grid."""
    # Use the same half-pixel origin as the stroke renderer. Both offsets
    # are in the local 100-unit cap frame, before rotation and shear.
    half = 50 * pixel / t.height
    attrs["style"] = "font-kerning:none;font-variant-ligatures:none"
    if advances := _drafting_advances(t):
        attrs["style"] += ";font-size-adjust:cap-height 0.98"
        attrs["transform"] += f" translate({_n(half)} {_n(half)})"
        x = -_X_ANCHOR[attrs["text-anchor"]] * _drafting_length(t, math.fsum(advances))
        attrs["text-anchor"] = "middle"
        node = SubElement(group, "text", attrs)
        for char, step in zip(t.text, advances):
            span = SubElement(node, "tspan", x=_n((x + step / 2) * 100))
            if char not in _NARROW:
                span.set("textLength", _n(0.92 * step * 100))
                span.set("lengthAdjust", "spacingAndGlyphs")
            span.text = char
            x += step
        return True
    if t.font != "Dotum.ttf":
        attrs["style"] += ";font-size-adjust:cap-height 0.96"
        attrs["transform"] += f" translate({_n(half - 3)} {_n(half - 1)})"
        step, align = _preview_grid(t)
        if align != 1:
            _symbol_cells(group, t, attrs, pitch * step, anchor_scale=align)
            return True
        return False
    # Keep the font's own advances in this spelling of the style. Allow
    # for the side bearings of the live fallback at thumbnail resolution.
    attrs["style"] += ";font-size-adjust:cap-height 1"
    attrs["transform"] += (
        f" translate({_n(half - 1)} {_n(half)}) scale({_n(1.08 * t.width_factor)} 1)"
    )
    SubElement(group, "text", attrs).text = _safe(t.text)
    return True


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


def _viewer_frame(t: Text, frame: str) -> str:
    if not t.box_slant:
        return frame
    # Apply the character shear before width scaling, keeping the
    # parent's shear and distinguishing label flips from INSERT flips.
    flip = t.mirror_direction in ((1.0, 0.0), (0.0, 1.0))
    slope = math.tan(t.box_slant) * t.width_factor
    shear = math.tan(t.slant) - _box_shear(t) + (-slope if flip else slope)
    return _text_frame(t, shear)


def _right_bearing(char: str) -> float:
    """Approximate the last blank margin in hundredths of a character box.

    These are broad shape classes measured with the Noto Sans CJK KR
    fallback. When a face is supplied, OutlineFont uses the actual bounds.
    """
    if "\uac00" <= char <= "\ud7a3":
        # The medial vowel determines the right edge of a Hangul block.
        # A final consonant can extend below a vertical stroke.
        index = ord(char) - 0xAC00
        vowel = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"[index // 28 % 21]
        if vowel in "ㅏㅑㅘ":
            return 4.5
        if vowel in "ㅗㅛㅜㅠㅡ":
            return 7.5
        if vowel in "ㅐㅒㅔㅖㅙㅞ":
            return 11.5 if index % 28 else 14
        return 15 if index % 28 else 18
    if char in "AVYK":
        return 0
    if char in "TFLWRX4/":
        return 4
    if char in "HIJMNU":
        return 14
    if char in "DGO1":
        return 8.5
    if char in "adhimnqu":
        return 12
    return 7


def _viewer_text(
    group: Element, t: Text, attrs: dict[str, str], *, screen: bool = False
) -> None:
    # KOSDIC Viewer 1.3.001, TrueType mode. In controlled sheets, the em
    # spanned 1.4 box heights. The top edge was 1.2 heights above the
    # baseline anchor. Neither PLANAR_EXTENT nor the gap changed the run.
    # A large internal em reduces rounding of the browser's ascent and
    # advances when a single letter covers hundreds of device pixels.
    unit = 1000 if screen else 100
    scale = t.height / unit
    attrs["font-size"] = _n(VIEWER_EM * unit) if screen else "140"
    attrs["text-rendering"] = "geometricPrecision"
    top = {"central": 0.7, "text-before-edge": 0.0}.get(attrs["dominant-baseline"], 1.2)
    attrs["y"] = _n(-top * unit)
    attrs["dominant-baseline"] = "text-before-edge"
    # Browsers anchor on the advance. The viewer aligns on the last
    # drawn edge. Estimate the final side bearing in hundredths of a box.
    last = t.text[-1]
    if not last.isspace():
        if screen:
            bearing = _right_bearing(last) * unit / 100
        else:
            bearing = 12 if unicodedata.east_asian_width(last) in ("W", "F") else 7
        attrs["x"] = _n(bearing * _X_ANCHOR[attrs["text-anchor"]])
    attrs["transform"] = _viewer_frame(t, attrs["transform"])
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
        *,
        screen: bool = False,
        outline_font: OutlineFont | None = None,
        preview_pixel: float | None = None,
    ) -> None:
        self.defs = defs
        self.fonts = font_map_keys(font_map)
        self.screen = screen
        self.outline_font = outline_font
        self.preview_pixel = preview_pixel
        self.viewer_text = viewer_text or screen
        self.legacy = version == "1.1"
        self.stroke_fonts = StrokeFonts(shx_fonts, screen=screen) if shx_fonts else None
        self.defined: set[str] = set()
        self.cell_scales: dict[str, list[float]] = {}
        self.stroke_rule = False

    def _define(
        self, char: str, glyph: Glyph, stacked: bool, *, cell: int | None = None
    ) -> str:
        suffix = "-v" if stacked else ""
        if cell is not None:
            suffix = "-cell" if cell == 0 else f"-cell-{cell}"
        name = f"glyph-{ord(char):X}{suffix}"
        if name in self.defined:
            return name
        attrs = {"class": "kosdic-cell" if cell is not None else "kosdic-glyph"}
        if self.screen:
            attrs.update({"vector-effect": "non-scaling-stroke", "stroke-width": "1"})
        elif cell is None and not self.stroke_rule:
            self.stroke_rule = True
            # Match the viewer's hairline on screen. Print and static
            # readers keep the proportional stroke width of the label.
            SubElement(self.defs, "style").text = (
                "@media screen{@supports (vector-effect:non-scaling-stroke){"
                ".kosdic-glyph{vector-effect:non-scaling-stroke;stroke-width:1}}}"
            )
        SubElement(self.defs, "path", attrs, id=name, d=glyph.path)
        self.defined.add(name)
        return name

    def _cell(self, char: str, glyph: Glyph, stretch: float) -> tuple[str, float]:
        # Bake the horizontal stretch into the glyph coordinates so the
        # round pen stays circular. A nonuniform SVG scale would make the
        # verticals and horizontals of a one-pixel letter different widths.
        scales = self.cell_scales.setdefault(char, [])
        if stretch not in scales and len(scales) < 8:
            scales.append(stretch)
        # Bound the number of glyph definitions even on a sheet with
        # per-label sizes. Apply any residual stretch to the closest one.
        index = min(range(len(scales)), key=lambda i: abs(scales[i] - stretch))
        ratio = scales[index]
        if ratio != 1 and self.stroke_fonts is not None:
            glyph = self.stroke_fonts.get(char, xscale=ratio) or glyph
        return self._define(char, glyph, False, cell=index), stretch / ratio

    def _stroke_cells(
        self,
        label: Element,
        t: Text,
        glyphs: list[Glyph],
        pitch: float,
        ax: float,
        ay: float,
    ) -> None:
        """Single-stroke approximation of the KOSCAD 1.1 symbol preview."""
        # The saved symbols have a cap including the round pen. Allocate
        # 8% to the pen, with a one-pixel minimum at thumbnail resolution.
        pixel = (self.preview_pixel or 0.0) / t.height
        height = 0.92
        pen = max(0.08, pixel)
        step = pitch / t.height
        if (
            not t.attribute
            and len(t.text) == 1
            and t.text.isascii()
            and t.extent
            and 0.5 < t.extent[0] / t.height < 1.3
        ):
            # An isolated letter can carry a measured advance of its own.
            step = t.extent[0] / t.height
        # Two KOSCAD 1.1 export conventions share the same 0.3332 gap.
        # The literal spelling in the file distinguishes proportional
        # advances from the fixed cells in the symbol library. This is a
        # preview heuristic only. Font lookup remains case-insensitive.
        draft = _drafting_advances(t) if 0 < pixel <= 1 else None
        fixed_pen = True
        if draft:
            advances = draft
            extent = math.fsum(advances)
            length = _drafting_length(t, extent)
            # The narrow final stem of a number has a long pen-up tail.
            # Exclude the excess side bearing when centring the field.
            if t.attribute and t.text[-1].isdigit():
                tail = 1 - glyphs[-1].ink_end / glyphs[-1].advance
                length -= max(0.0, tail - 0.2) * advances[-1]
            bearing = ax * (length - extent)
            height = 0.98
            pen = max(0.01, pixel)
        elif t.font == "Dotum.ttf":
            advances = [g.advance * t.width_factor * 0.98 for g in glyphs]
            extent = math.fsum(advances)
            bearing = 0.01
            fixed_pen = False
        else:
            stretch, align = _preview_grid(t)
            advances = [step * stretch * _columns(ch) for ch in t.text]
            extent = math.fsum(advances)
            bearing = 0.03 + ax * (align - 1) * extent
            # Keep the natural pen of an isolated lowercase letter.
            fixed_pen = len(t.text) != 1 or not t.text.islower()
        x = -ax * extent + pixel / 2 - bearing
        y = -ay + (1 - height) / 2 - pixel / 2
        label.set("shape-rendering", "crispEdges")
        for char, glyph, width in zip(t.text, glyphs, advances):
            if glyph.path:
                sx = width / glyph.advance
                if fixed_pen:
                    name, residual = self._cell(char, glyph, sx / height)
                    sx = height * residual
                else:
                    name, residual = self._cell(char, glyph, 1.0)
                    sx *= residual
                SubElement(
                    label,
                    "use",
                    {
                        "xlink:href": f"#{name}",
                        "transform": f"translate({_n(x)} {_n(y)}) scale({_n(sx)} {_n(height)})",
                        "stroke-width": _n(pen / math.sqrt(sx * height)),
                    },
                )
            x += width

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
        # The viewer uses stacked SHX instructions only for DOWN. Ordinary
        # SVG follows all four paths, including LEFT and UP.
        stacked = t.path == "down" or (t.path == "up" and not self.screen)
        # SHX has independent glyphs. Lay them out from the left or top
        # while retaining the logical order in the accessible label.
        reverse = not self.screen and t.path in ("left", "up")
        chars = t.text[::-1] if reverse else t.text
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
        # Sum fractional advances consistently across Python versions.
        length = math.fsum(g.advance for g in glyphs[:-1]) + glyphs[-1].ink_end
        ax = _X_ANCHOR[anchor]
        ay = _Y_ANCHOR.get(baseline, 0.0)
        pitch = (
            _symbol_pitch(t) if self.preview_pixel is not None and self.legacy else None
        )
        if stacked:
            # A vertical KOSDIC glyph starts at the top centre of its cell.
            x, y = 0.5 - ax, (1 - ay) * length
        else:
            x, y = -ax * length, -ay
        x -= y * shear
        xscale = t.height if pitch else t.height * t.width_factor
        attrs = {
            "role": "img",
            "aria-label": _safe(t.text),
            "stroke": color,
            "fill": "none",
            "stroke-width": "0.032",
            "stroke-linecap": "round",
            "transform": f"{transform} scale({_n(xscale)} {_n(-t.height)})",
        }
        label = SubElement(group, "g", attrs)
        SubElement(label, "title").text = _safe(t.text)
        if pitch:
            self._stroke_cells(label, t, glyphs, pitch, ax, ay)
            return True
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
    # In the viewer's TrueType display a single active face is shared
    # across source presets, including SHX names. Paper uses each face.
    family = override or (None if lettering.screen else t.font)
    attrs = {
        "fill": color,
        "stroke": "none",
        "font-size": _n(t.height),
        "text-anchor": anchor,
        "dominant-baseline": baseline,
        "font-family": svg_family(family, explicit=bool(override)),
        "transform": transform,
        "{http://www.w3.org/XML/1998/namespace}space": "preserve",
    }
    if lettering.screen and t.text and _single_line(t.text) and t.height / 100 > 0:
        # In TrueType mode all four path settings are drawn horizontally.
        if not override and lettering.outline_font:
            top = {"central": 0.7, "text-before-edge": 0.0}.get(baseline, 1.2)
            if lettering.outline_font.draw(
                lettering.defs,
                group,
                t,
                color,
                _viewer_frame(t, transform),
                _X_ANCHOR[anchor],
                top,
            ):
                return
        # The viewer advances one character at a time, even for pairs
        # such as AV. Keep the live fallback on the same spacing model.
        attrs["style"] = "font-kerning:none;font-variant-ligatures:none"
        _viewer_text(group, t, attrs, screen=True)
        return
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
            pixel = lettering.preview_pixel
            if (
                pixel
                and 0 < pixel <= t.height
                and len(t.text) <= 64
                and _preview_label(group, t, attrs, pixel, pitch / scale)
            ):
                return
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
