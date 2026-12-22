"""Outline lettering from a local OpenType face for the viewer SVG."""

from __future__ import annotations

import re
import struct
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from xml.etree.ElementTree import Element, SubElement

from ._fonts import ViewerFont, viewer_face
from ._svg_common import _n, _safe
from .drawing import Text

# Keep combining sequences, bidirectional scripts and complex shaping in
# the browser. A run is either entirely outlined or entirely live text.
_SIMPLE = re.compile(
    r"[ -~\u00a0-\u02af\u0370-\u0481\u0490-\u052f\u2000-\u200a"
    r"\u2010-\u2027\u2030-\u205e\u2100-\u25ff\u3000-\u303f"
    r"\u3041-\u3096\u30a0-\u30ff\u3400-\u9fff\uac00-\ud7a3\uff01-\uffef]+"
)
# Measured em per box height in the viewer's outline mode.
VIEWER_EM = 1.394


@dataclass(frozen=True)
class _Outline:
    path: str
    advance: float
    right: float


def _simple(text: str) -> bool:
    return bool(_SIMPLE.fullmatch(text)) and not any(
        unicodedata.category(char)[0] in "MC" for char in text
    )


def _outlines(font: Any, chars: set[str]) -> dict[str, _Outline]:
    from fontTools.pens.boundsPen import BoundsPen
    from fontTools.pens.svgPathPen import SVGPathPen
    from fontTools.pens.teePen import TeePen

    class ViewerPen(TeePen):
        # The viewer treats successive off-curve points as quadratic
        # controls even for a cubic CFF outline. qCurveTo inserts the
        # implicit on-curve midpoint between consecutive controls.
        def curveTo(self, *points: Any) -> None:
            self.qCurveTo(*points)

    cmap = font.getBestCmap()
    if not cmap:
        raise ValueError("Missing Unicode mapping")
    glyphs = font.getGlyphSet()
    result = {}
    for char in sorted(chars):
        name = cmap.get(ord(char))
        if not name or name == ".notdef":
            continue
        path = SVGPathPen(glyphs, ntos=_n)
        bounds = BoundsPen(glyphs)
        glyph = glyphs[name]
        glyph.draw(ViewerPen(path, bounds))
        right = bounds.bounds[2] if bounds.bounds else glyph.width
        result[char] = _Outline(path.getCommands(), glyph.width, right)
    return result


class OutlineFont:
    """Read only the explicitly requested face and keep just the used paths."""

    def __init__(self, spec: ViewerFont, texts: Iterable[str]):
        try:
            from fontTools.ttLib import TTFont, TTLibError
        except ImportError as exc:
            raise ImportError("Install ezkosdic[viewer] for font outlines") from exc

        path, index = viewer_face(spec)
        self.defined: set[str] = set()
        chars = {c for text in texts if _simple(text) for c in text}
        try:
            with path.open("rb") as stream:
                kind = stream.read(4)
                if kind not in (b"ttcf", b"OTTO", b"true", b"\x00\x01\x00\x00"):
                    raise ValueError("Expected an OpenType font or collection")
                if index and kind != b"ttcf":
                    raise ValueError("A nonzero font index needs a collection")
                stream.seek(0)
                with TTFont(stream, fontNumber=index, lazy=True) as font:
                    self.units = font["head"].unitsPerEm
                    self.ascent = font["hhea"].ascent
                    if not self.units:
                        raise ValueError("Missing em size")
                    self.glyphs = _outlines(font, chars)
        except (TTLibError, KeyError, IndexError, ValueError, struct.error) as exc:
            raise ValueError(
                f"Invalid or unsupported viewer font {path}: {exc}"
            ) from exc

    def draw(
        self,
        defs: Element,
        group: Element,
        t: Text,
        color: str,
        frame: str,
        anchor: float,
        top: float,
    ) -> bool:
        text = t.text
        if not text.strip() or not _simple(text):
            return False
        run = []
        for char in text:
            glyph = self.glyphs.get(char)
            if glyph is None or (not glyph.path and not char.isspace()):
                return False
            run.append(glyph)
        length = sum(g.advance for g in run[:-1]) + run[-1].right
        scale = t.height * VIEWER_EM / self.units
        x = -anchor * length
        y = top * self.units / VIEWER_EM - self.ascent
        label = SubElement(
            group,
            "g",
            {
                "role": "img",
                "aria-label": _safe(text),
                "fill": color,
                "shape-rendering": "geometricPrecision",
                "transform": f"{frame} scale({_n(scale * t.width_factor)} {_n(-scale)})",
            },
        )
        SubElement(label, "title").text = _safe(text)
        for char, glyph in zip(text, run):
            if glyph.path:
                name = f"outline-{ord(char):X}"
                if name not in self.defined:
                    SubElement(defs, "path", id=name, d=glyph.path)
                    self.defined.add(name)
                SubElement(
                    label,
                    "use",
                    {
                        "xlink:href": f"#{name}",
                        "transform": f"translate({_n(x)} {_n(y)})",
                    },
                )
            x += glyph.advance
        return True
