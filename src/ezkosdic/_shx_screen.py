"""KOSDIC Viewer stroke outlines. Loaded only for explicitly supplied SHX."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

from ezdxf.fonts.glyphs import GlyphPath
from ezdxf.fonts.shapefile import ShapeRenderer
from ezdxf.math import Vec2
from ezdxf.path import Path


class _ScreenPen(ShapeRenderer):
    def draw_bulge(self, x: float, y: float, bulge: float) -> None:
        if not self.pen_down or not bulge:
            self.draw_displacement(x, y)
            return
        # On enlarged KOSDIC letters the viewer bisects a bulge until
        # the resulting chords span about 20 degrees or less. The vertices
        # also determine the last drawn edge used by centre/right alignment.
        ratio = bulge / 127.0
        angle = 4 * math.atan(ratio)
        segments = 1
        while abs(angle) > segments * math.radians(20):
            segments *= 2
        if segments == 1:
            self.draw_displacement(x, y)
            return
        start = self.current_location
        chord = Vec2(x, y) * self.vector_length
        centre = start + chord * 0.5 + chord.orthogonal() * ((1 / ratio - ratio) / 4)
        for i in range(1, segments):
            self.p.line_to(centre + (start - centre).rotate(angle * i / segments))
        self.p.line_to(start + chord)


def screen_glyph(lookup: Callable[[int], Sequence[int]], stacked: bool) -> GlyphPath:
    pen = _ScreenPen(Path(), lookup, stacked=stacked)
    pen.render(-1)
    return GlyphPath(pen.p)
