"""Live text, legacy symbol spacing and optional stroke glyphs for SVG."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING
from xml.etree.ElementTree import Element, SubElement

from ._fonts import font_map_keys, substitute, svg_family
from ._outline import VIEWER_EM, OutlineFont
from ._preview import r15_source
from ._shx import Glyph, ShxFonts, StrokeFonts
from ._svg_common import _n, _safe
from .drawing import Text

if TYPE_CHECKING:
    from ._preview_fit import PreviewFit
    from ._preview_letters import StrokeFit
    from .document import Info

# A small allowance for the side bearings around the ink of a Dotum
# character. Keep narrow punctuation and stems at their natural width.
_CELL_ADVANCE = 1.05
_NARROW = " Iil.:|"
_SPACED_HANGUL = re.compile(r"[가-힣](?: {2,}[가-힣])+")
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


def _symbol_pitch(t: Text, *, thumbnail: bool = False) -> float | None:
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
        # In a thumbnail the plus-minus sign occupies one Latin cell.
        and _CELL_TEXT.fullmatch(t.text.replace("±", "+") if thumbnail else t.text)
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
    compact: bool = False,
    empty_pair: bool = False,
    slash: bool = False,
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
    if empty_pair:
        # Leave the blank field on its original grid. Its delimiters
        # occupy only three fifths of a Latin cell each.
        advance -= 2 * (1 - 0.6)
    elif slash:
        advance -= 1 - 0.65
    attrs["textLength"] = _n(pitch * advance)
    attrs["lengthAdjust"] = "spacingAndGlyphs"
    node = SubElement(group, "text", attrs)
    left = -anchor * sum(columns)
    for ch, count in zip(t.text, columns):
        n = 0.5 if compact and ch == "I" else count
        center = left + n / 2
        if empty_pair:
            center += {"(": -0.15, ")": 0.06}.get(ch, 0.0)
        span = SubElement(node, "tspan", x=_n(center * pitch))
        if ch not in _NARROW:
            width = 0.6 if empty_pair else _CELL_ADVANCE
            if slash:
                # Keep the slash inside one cell, with its descender
                # balanced against the capitals on either side.
                if ch == "/":
                    width = 0.65
                    span.set("y", _n(float(attrs.get("y", "0")) - 8))
                else:
                    span.set("y", attrs.get("y", "0"))
            span.set("textLength", _n(width * pitch * n))
            span.set("lengthAdjust", "spacingAndGlyphs")
        span.text = ch
        left += n


def _field_pitch(t: Text) -> float:
    """Measured width per Latin cell, in units of the nominal half pitch."""
    name = t.attribute.tag if t.attribute else t.text
    if not name or not name.isascii() or not t.extent:
        return 0.0
    return t.extent[0] / (len(name) * t.height * t.width_factor * 0.6666)


def _compact_field(t: Text) -> bool:
    # Short ASCII keys and values in compact WGTXT rows use the symbol
    # pitch. Long table fields and decimal columns retain drafting cells.
    name = t.attribute.tag if t.attribute else t.text
    return (
        t.font == "dotum.ttf"
        and t.style_name == "WGTXT"
        and len(name) <= 8
        and t.text.isascii()
        and " " not in t.text
        and "." not in t.text
        and 0.8 <= _field_pitch(t) <= 1.1
    )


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
    if t.font != "dotum.ttf" or _compact_field(t):
        return None
    # Survey annotations can have a bilingual field tag, e.g. a Latin
    # abbreviation followed by the Korean quantity. Their digits occupy
    # a full cap height even on rotated, multi-word lines.
    tag = t.attribute.tag if t.attribute else ""
    survey = (
        t.style_name == "WGTXT"
        and bool(re.match(r"[A-Za-z]+[가-힣]", tag))
        and any(c.isdigit() for c in t.text)
        and _columns(t.text) <= 32
    )
    if survey:
        return [
            (10 if c in ".,:" else 18 if c == " " else 21 if c.isascii() else 28) / 21
            for c in t.text
        ]
    wide = t.style_name == "WMTXT" and bool(tag) and 1.2 <= _field_pitch(t) <= 1.65
    if (
        (t.style_name not in _DRAFTING_STYLES and not number and not wide)
        or _columns(t.text) > 12
        or (not tag.isascii() and t.style_name != "LANETEXT")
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
        (10 if c in ".,:I" else 12 if c == " " else 20 if c.isascii() else 28)
        * factor
        / 21
        for c in t.text
    ]


def _drafting_frame(
    t: Text, extent: float, anchor: float, r15: bool
) -> tuple[float, float]:
    """Return a run's local origin and cap height for either text renderer."""
    if t.attribute and t.style_name in _TABLE_STYLES:
        # Table anchors are measured before expanding the cells.
        extent *= t.width_factor
    if (
        r15
        and t.attribute
        and t.style_name == "WGTXT"
        and t.alignment in ("baseline left", "baseline right")
        and re.fullmatch(r"[가-힣]+", t.text)
    ):
        # R15 Hangul survey labels straddle the start or end point by
        # about a quarter cap. The correction rotates with the baseline.
        return -anchor * extent + (anchor - 0.5) / 2, 0.92
    return -anchor * extent, 0.98


def _spaced_heading(t: Text) -> bool:
    return (
        not t.attribute
        and t.alignment == "baseline left"
        and _SPACED_HANGUL.fullmatch(t.text) is not None
    )


def _single_cap(t: Text) -> bool:
    # In the fixed-pitch style the extent often measures the face of a
    # free-standing capital. Its cell still takes the normal half pitch.
    return (
        t.font == "dotum.ttf"
        and not t.attribute
        and len(t.text) == 1
        and "A" <= t.text <= "Z"
        and t.text not in _NARROW
        and t.width_factor <= 1
        and t.extent is not None
        and 0.5 < t.extent[0] / t.height < 1.3
    )


def _preview_grid(t: Text, r15: bool = False) -> tuple[float, float]:
    """Separate the rendered cell pitch and the scale used for alignment."""
    if t.font != "dotum.ttf" or len(t.text) < 2:
        return 1.0, 1.0
    # Centre compressed room labels on the uncompressed run. Their
    # letters still use the stored width factor.
    if (
        t.style_name == "TXT-T"
        and t.alignment == "middleline centre"
        and not t.attribute
        and t.width_factor < 1
    ):
        return 1.0, 1 / t.width_factor
    # Some R15 English place names are wider than their stored pitch.
    # Left-anchored single words nevertheless use the same half cells.
    if (
        r15
        and t.style_name == "SIGNTXT"
        and t.attribute
        and t.width_factor > 1
        and t.alignment == "middleline left"
        and re.fullmatch(r"[A-Z][a-z]+", t.text)
    ):
        return 1 / t.width_factor, t.width_factor
    # Compressed symbol identifiers and sign measurements behave like
    # table values. R15 place names also retain full-width syllables,
    # with the anchor still relative to the compressed box.
    if t.attribute and t.width_factor < 1:
        if t.style_name == "SYMBTEXT":
            return 1 / t.width_factor, t.width_factor
        if t.style_name == "SIGNTXT":
            place = r15 and re.fullmatch("[가-힣]+", t.text)
            measurement = len(t.text) > 3 and (
                (t.text.isascii() and t.text[0].isdigit())
                or re.fullmatch(r"[가-힣]+[0-9]+(?:\.[0-9]+)?[A-Za-z]+", t.text)
            )
            # Compressed R15 exit codes share that convention. Keep
            # purely numeric route shields at the recorded width.
            code = r15 and re.fullmatch(r"[0-9]{2,}[A-Z]", t.text)
            # Right-aligned distances are followed by a separate unit.
            distance = t.alignment == "baseline right" and re.fullmatch(
                r"[0-9]{3}", t.text
            )
            if place or measurement or code or distance:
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
        return 1.0, 1.375 if len(t.text) == 4 else 1.3
    return 1.0, 1.0


def _preview_label(
    group: Element,
    t: Text,
    attrs: dict[str, str],
    pixel: float,
    pitch: float,
    lettering: Lettering,
) -> bool:
    """Position a live KOSCAD 1.1 symbol on the saved thumbnail grid."""
    # Use the same half-pixel origin as the stroke renderer. Both offsets
    # are in the local 100-unit cap frame, before rotation and shear.
    half = 50 * pixel / t.height
    attrs["style"] = "font-kerning:none;font-variant-ligatures:none"
    advances = _drafting_advances(t)
    fit = lettering.fit
    step, align = _preview_grid(t, lettering.r15)
    if fit:
        from ._preview_live import live_label

        cells = advances or [_columns(c) * step * pitch / 100 for c in t.text]
        ax = _X_ANCHOR[attrs["text-anchor"]] * align
        ay = float(attrs.get("y", "0")) / 100
        if live_label(fit, group, attrs, t, cells, ax, ay, bool(advances)):
            return True
    if not advances and _spaced_heading(t):
        # These titles retain the full Hangul pitch but use the shorter
        # font advance for spaces (about 0.46 caps in the stroke face).
        advances = [
            0.46 * t.width_factor if c == " " else 2 * pitch / 100 for c in t.text
        ]
    if advances:
        x, cap = _drafting_frame(
            t, math.fsum(advances), _X_ANCHOR[attrs["text-anchor"]], lettering.r15
        )
        attrs["style"] += ";font-size-adjust:cap-height " + _n(cap)
        attrs["transform"] += f" translate({_n(half)} {_n(half - (0.98 - cap) * 50)})"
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
        field = (
            t.font == "dotum.ttf"
            and t.style_name == "SYMBTEXT"
            and t.attribute is not None
        )
        sign = t.font == "dotum.ttf" and t.style_name == "SIGNTXT"
        slash = (
            t.font == "dotum.ttf"
            and t.height >= 24 * pixel
            and re.fullmatch(r"[A-Z]/[A-Z]", t.text) is not None
        )
        # Some browsers resolve weight 300 to a regular CJK face. Its
        # wider stems are particularly visible on large single capitals.
        if (
            t.font == "dotum.ttf"
            and t.height >= 32 * pixel
            and len(t.text) == 1
            and (t.text in "BDEFIKLPRT" or _single_cap(t))
        ):
            attrs["font-family"] = "Noto Sans CJK KR Light, " + attrs["font-family"]
        if (
            sign
            and t.text.isascii()
            and t.text[0].isupper()
            and any(c.islower() for c in t.text)
        ):
            # Short lowercase bodies and descenders in Romanized names.
            attrs["font-family"] = "Lato, " + attrs["font-family"]
        empty_pair = bool(field and re.fullmatch(r"\( +\)", t.text))
        cap = 0.88 if empty_pair else 0.96
        attrs["style"] += ";font-size-adjust:cap-height " + _n(cap)
        compact = _compact_field(t)
        bearing = 8 if compact else 3
        attrs["transform"] += f" translate({_n(half - bearing)} {_n(half - 1)})"
        if empty_pair:
            # Parentheses descend below a Latin baseline. Centre their
            # full ink height and preserve all spaces in the attribute.
            attrs["y"] = _n(float(attrs.get("y", "0")) - 13)
            _symbol_cells(
                group, t, attrs, pitch * step, anchor_scale=align, empty_pair=True
            )
            return True
        if _single_cap(t) or (field and t.text == "t") or (sign and t.text == "m"):
            attrs["textLength"] = _n((0.5 if t.text == "t" else _CELL_ADVANCE) * pitch)
            attrs["lengthAdjust"] = "spacingAndGlyphs"
            SubElement(group, "text", attrs).text = t.text
            return True
        # Natural word spacing squeezes the gap between Hangul words
        # and between a unit and its caption. Use the original grid for
        # runs mixing full and half cells.
        mixed = (
            sign
            and not t.attribute
            and not t.text.isascii()
            and any(c.isascii() for c in t.text)
        )
        if align != 1 or compact or mixed or slash:
            _symbol_cells(
                group,
                t,
                attrs,
                pitch * step,
                anchor_scale=align,
                compact=compact,
                slash=slash,
            )
            return True
        return False
    # The stems of separately placed, proportional capitals sometimes
    # overlap by design. Keep their individual baseline anchors, allowing
    # for the wider bearing of upright strokes in the light fallback.
    if (
        t.font == "Dotum.ttf"
        and not t.attribute
        and t.alignment == "baseline left"
        and len(t.text) == 1
        and t.text in "BDEFHIKLMNPRT"
        and t.height >= 32 * pixel
    ):
        attrs["font-family"] = "Noto Sans CJK KR Light, " + attrs["font-family"]
        attrs["style"] += ";font-size-adjust:cap-height 1"
        attrs["transform"] += (
            f" translate({_n(half - 4)} 0) scale({_n(1.06 * t.width_factor)} 1)"
        )
        SubElement(group, "text", attrs).text = t.text
        return True
    # Keep the font's own advances in this spelling of the style. Allow
    # for the side bearings of the live fallback at thumbnail resolution.
    attrs["style"] += ";font-size-adjust:cap-height 1"
    attrs["transform"] += f" translate({_n(half - 1)} {_n(half)})"
    if (
        t.style_name == "WGTXT"
        and t.attribute
        and _columns(t.text) > _columns(t.attribute.tag)
        and re.search(r"[0-9]\.[0-9]", t.text)
    ):
        # Water levels can be much longer than the field name measured
        # in PLANAR_EXTENT. Anchor the full value at the symbol pitch.
        attrs["textLength"] = _n(_CELL_ADVANCE * pitch * _columns(t.text))
        attrs["lengthAdjust"] = "spacingAndGlyphs"
    else:
        attrs["transform"] += f" scale({_n(1.08 * t.width_factor)} 1)"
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
        info: Info,
        font_map: Mapping[str, str] | None,
        shx_fonts: ShxFonts,
        viewer_text: bool,
        *,
        screen: bool = False,
        outline_font: OutlineFont | None = None,
        preview_pixel: float | None = None,
        fit: PreviewFit | None = None,
    ) -> None:
        self.defs = defs
        self.fonts = font_map_keys(font_map)
        self.screen = screen
        self.outline_font = outline_font
        self.preview_pixel = preview_pixel
        self.fit = fit
        self.viewer_text = viewer_text or screen
        self.legacy = info.version == "1.1"
        self.r15 = self.legacy and bool(preview_pixel) and r15_source(info)
        self.stroke_fit: StrokeFit | None = None
        if fit and shx_fonts and self.legacy:
            from ._preview_letters import StrokeFit

            self.stroke_fit = StrokeFit(fit)
        self.stroke_fonts = (
            StrokeFonts(shx_fonts, screen=screen, sample=self.stroke_fit is not None)
            if shx_fonts
            else None
        )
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
            and not (pixel and _single_cap(t))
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
            origin, height = _drafting_frame(t, extent, ax, self.r15)
            # The narrow final stem of a number has a long pen-up tail.
            # Exclude the excess side bearing when centring the field.
            if t.attribute and t.text[-1].isdigit():
                tail = 1 - glyphs[-1].ink_end / glyphs[-1].advance
                origin += ax * max(0.0, tail - 0.2) * advances[-1]
            pen = max(0.01, pixel)
        elif t.font == "Dotum.ttf":
            advances = [g.advance * t.width_factor * 0.98 for g in glyphs]
            extent = math.fsum(advances)
            origin = -ax * extent - 0.01
            fixed_pen = False
        else:
            stretch, align = _preview_grid(t, self.r15)
            advances = [step * stretch * _columns(ch) for ch in t.text]
            if 0 < pixel <= 1 and _spaced_heading(t):
                advances = [
                    min(w, g.advance * t.width_factor) if c == " " else w
                    for c, g, w in zip(t.text, glyphs, advances)
                ]
            extent = math.fsum(advances)
            origin = -ax * align * extent - 0.03
            if _compact_field(t):
                # The stem advances half a cell. Centre the field using
                # the nominal run length before shortening the advance.
                advances = [v / 2 if c == "I" else v for c, v in zip(t.text, advances)]
                origin = -ax * extent - 0.08
            # Keep the natural pen of an isolated lowercase letter.
            fixed_pen = len(t.text) != 1 or not t.text.islower()
        x = origin + pixel / 2
        y = -ay + (1 - height) / 2 - pixel / 2
        fitted = None
        if self.stroke_fit:
            fitted = self.stroke_fit.cells(t, glyphs, ax, x, y, advances, height, pen)
            if fitted:
                label.set("data-preview-fit", "lettering")
        label.set("shape-rendering", "crispEdges")
        for i, (char, glyph, advance) in enumerate(zip(t.text, glyphs, advances)):
            if glyph.path:
                u, v, width, cap, weight = (
                    fitted[i] if fitted else (x, y, advance, height, pen)
                )
                # Parentheses and the narrow lowercase t keep their
                # natural stroke aspect within a full symbol cell.
                if (
                    not fitted
                    and 0 < pixel <= 1
                    and t.font == "dotum.ttf"
                    and t.style_name == "SYMBTEXT"
                    and char in "()t"
                    and (0.5 if char == "t" else 0.65) * width
                    <= glyph.advance * cap
                    < width
                ):
                    u += (width - glyph.advance * cap) / 2
                    width = glyph.advance * cap
                sx = width / glyph.advance
                if (
                    fitted
                    and self.stroke_fit
                    and "가" <= char <= "힣"
                    and (parts := self.stroke_fit.columns(t, glyph, fitted[i]))
                ):
                    for path, bottom, part_height in parts:
                        SubElement(
                            label,
                            "path",
                            {
                                "d": path,
                                "transform": f"translate({_n(u)} {_n(bottom)}) scale({_n(sx)} {_n(part_height)})",
                                "stroke-width": _n(
                                    weight / math.sqrt(sx * part_height)
                                ),
                            },
                        )
                    x += advance
                    continue
                if fixed_pen:
                    name, residual = self._cell(char, glyph, sx / cap)
                    sx = cap * residual
                else:
                    name, residual = self._cell(char, glyph, 1.0)
                    sx *= residual
                SubElement(
                    label,
                    "use",
                    {
                        "xlink:href": f"#{name}",
                        "transform": f"translate({_n(u)} {_n(v)}) scale({_n(sx)} {_n(cap)})",
                        "stroke-width": _n(weight / math.sqrt(sx * cap)),
                    },
                )
            x += advance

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
            _symbol_pitch(t, thumbnail=True)
            if self.preview_pixel is not None and self.legacy
            else None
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
    pitch = (
        _symbol_pitch(t, thumbnail=lettering.preview_pixel is not None)
        if lettering.legacy
        else None
    )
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
                and _preview_label(group, t, attrs, pixel, pitch / scale, lettering)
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
