"""Estimate cells for isolated, selectable Latin and Hangul lettering."""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from xml.etree.ElementTree import Element, SubElement

import numpy as np

from ._preview_fit import PreviewFit
from ._svg_common import _n
from .drawing import Text


def _isolated(crop: np.ndarray) -> tuple[np.ndarray, np.ndarray, float] | None:
    """Ignore frames, lines and partial characters crossing the search box."""
    if not crop.size or crop.size > 65_536:
        return None
    h, w = crop.shape
    if not 5 <= crop.sum() <= 8192:
        return None
    pitch = w + 2
    pixels = set(np.flatnonzero(np.pad(crop, 1)).tolist())
    border = [p for p in pixels if p // pitch in (1, h) or p % pitch in (1, w)]
    offsets = (-pitch - 1, -pitch, -pitch + 1, -1, 1, pitch - 1, pitch, pitch + 1)
    while border:
        p = border.pop()
        if p in pixels:
            pixels.remove(p)
            border.extend(p + d for d in offsets if p + d in pixels)
    if not pixels:
        return None
    # Twice the ink area divided by its perimeter estimates the width
    # of thin stems without assuming the same density for I and M.
    half_perimeter = sum(
        (p + 1 not in pixels) + (p + pitch not in pixels) for p in pixels
    )
    y, x = np.divmod(np.array(list(pixels)), pitch)
    return x - 1, y - 1, len(pixels) / half_perimeter


def _weight(stem: float) -> str:
    return str(100 * (1 + bisect_right((0.04, 0.06, 0.105), stem)))


_LARGE_CAPS = {
    "C": (0.10, 0.84),
    "E": (0.18, 0.72),
    "M": (0.135, 0.73),
    "R": (0.17, 0.77),
    "S": (0.09, 0.83),
}


def _margins(char: str, single: bool, large: bool) -> tuple[float, float]:
    """Approximate left bearing and ink width as fractions of live advance."""
    # On large fixed-pitch symbols the difference between a cap's two
    # bearings can span several pixels. Approximate the ink of the live
    # Korean sans-serif fallback, including the wide left bearing of F/L.
    if large:
        if char in "HNU":
            return 0.15, 0.71
        if char in "FL":
            return 0.20, 0.76
        if char in _LARGE_CAPS:
            return _LARGE_CAPS[char]
        if "가" <= char <= "힣":
            return 0.05, 0.90
    if single and "가" <= char <= "힣":
        return 0.065, 0.87
    if char in "AVWXYZ4/":
        return 0.02, 0.96
    if char in "BDEHMNPU1":
        return 0.155, 0.75
    if char in "FKLR":
        return 0.17, 0.8
    return {
        "G": (0.08, 0.81),
        "I": (0.365, 0.27),
        "J": (0.08, 0.74),
        "T": (0.05, 0.9),
        "-": (0.12, 0.76),
        ".": (0.30, 0.40),
        ":": (0.30, 0.40),
        "(": (0.30, 0.58),
        ")": (0.12, 0.58),
    }.get(char, (0.08, 0.84))


def _syllables(text: str, cols: np.ndarray, width: float) -> list[np.ndarray] | None:
    """Group disconnected Hangul components using the source cell pitch."""
    # Spaces take a half cell. Derive the likely divisions from the two
    # outside edges, allowing about a tenth of a cell for each bearing.
    advances = np.array([0.5 if c == " " else 1 for c in text])
    centers = (np.cumsum(advances) - 0.5)[advances == 1]
    divisions = (centers[1:] + centers[:-1]) / 2
    span = advances.sum()
    cuts = cols[0] + (cols[-1] - cols[0]) * (divisions - 0.1) / (span - 0.2)
    indices = np.searchsorted(cols, cuts)
    # Require empty columns at every division. Inside a syllable, gaps
    # between its strokes can be wider than the actual inter-cell gap.
    if not 0 < indices[0] <= indices[-1] < len(cols):
        return None
    if np.any(np.diff(indices) <= 0) or np.any(cols[indices] - cols[indices - 1] < 2):
        return None
    groups = np.split(cols, indices)
    widths = [(part[-1] - part[0] + 1) * span / width for part in groups]
    if min(widths) < max(0.55, 0.68 * max(widths)) or max(widths) > 1.1:
        return None
    return groups


def _measure_cells(
    t: Text,
    x: np.ndarray,
    y: np.ndarray,
    cols: np.ndarray,
    h: float,
    width: float,
    dx: float,
    large: bool,
) -> tuple[list[tuple[float, float]], np.ndarray, dict[int, float]] | None:
    """Find the horizontal centres, advances and common vertical bounds."""
    letters = t.text.replace(" ", "")
    if len(letters) > 1 and all(not c.isascii() for c in letters):
        groups = _syllables(t.text, cols, width * h)
        if groups is None:
            return None
        intervals = groups
    else:
        intervals = np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1)
    if len(intervals) != len(letters):
        # A single Hangul syllable can have disconnected components.
        korean = [i for i, c in enumerate(letters) if not c.isascii()]
        n = len(intervals) - len(letters) + 1
        if len(korean) != 1 or n not in (2, 3):
            return None
        j = korean[0]
        intervals[j : j + n] = [np.concatenate(intervals[j : j + n])]
    cells = []
    caps = []
    bars: dict[int, float] = {}
    j = 0
    for i, c in enumerate(t.text):
        if c == " ":
            begin, end = intervals[j - 1][-1] + 1, intervals[j][0]
            if end - begin < 0.16 * h:
                return None
            start = len(t.text[:i].rstrip(" "))
            stop = len(t.text) - len(t.text[i:].lstrip(" "))
            center = begin + (end - begin) * (i - start + 0.5) / (stop - start)
            cells.append(((center + dx) / h, 0.33))
            continue
        run = intervals[j]
        j += 1
        low = (run[0] + dx) / h
        w = (run[-1] + 1 - run[0]) / h
        if w > (1 if c.isascii() else 1.45) or (
            len(t.text) == 1 and w > max(1.12 * width, 0.72)
        ):
            return None
        if c == "-" and h >= 15:
            # A drafting hyphen is often a long bar at half cap height.
            # Only infer its height from a separate thin horizontal mark.
            rows = y[(x >= run[0]) & (x <= run[-1])]
            if rows.max() + 1 - rows.min() < min(w * h / 3, 0.15 * h):
                bars[i] = float(rows.min() + rows.max() + 1) / 2
        if c.isalnum():
            # An isolated line or the edge of a box can have the right
            # height for a letter without having its width.
            min_width = 0.16 if c.isascii() else 0.62
            if c not in "I1" and w < min_width * min(1, t.width_factor):
                return None
            if c == "I" and w > 0.30:
                return None
            rows = y[(x >= run[0]) & (x <= run[-1])]
            if not 0.68 <= (rows.max() - rows.min() + 1) / h <= 1.35:
                return None
            top, bottom = float(rows.min()), float(rows.max() + 1)
            if not c.isascii():
                # A single partial syllable does not constrain both axes.
                if len(t.text) == 1 and (w < t.width_factor or bottom - top < h):
                    return None
                # Hangul bodies extend above and below a Latin capital.
                cap = (bottom - top) / (1.22 if large else 1.20)
                bottom -= 0.08 * cap
                top = bottom - cap
            caps.append((top, bottom))
        side, ink = _margins(c, len(t.text) == 1, large)
        step = w / ink
        pos = low + (0.5 - side) * step
        if c == "1":
            # The source stroke often has no foot. Align the upright.
            pos += 0.2 * step
        cells.append((pos, step))
    if not caps:
        return None
    return cells, np.median(caps, axis=0), bars


def live_label(
    fit: PreviewFit,
    group: Element,
    attrs: dict[str, str],
    t: Text,
    advances: list[float],
    ax: float,
    ay: float,
    drafting: bool,
) -> bool:
    """Require one clear ink interval per source character, in source order."""
    h = t.height * fit.grid.zoom
    if (
        not 9 <= h <= 135
        or t.rotation
        or t.slant
        or t.mirrored
        or not fit.remaining_labels
        or t.text != t.text.strip()
        or not (
            re.fullmatch(r"[가-힣 ]{1,24}", t.text)
            or (
                "  " not in t.text
                and re.fullmatch(r"[A-Z0-9가-힣.(): /+=-]{1,16}", t.text)
            )
        )
    ):
        return False
    fit.remaining_labels -= 1
    cx, cy = fit.device(t.insert)
    width = sum(advances)
    if not 0 < width <= 64 or not all(map(math.isfinite, (cx, cy, ax))):
        return False
    left = -ax * width
    margin = 0.35 * max(1, width)
    x0 = max(0, math.floor(cx + (left - margin) * h))
    x1 = min(fit.grid.cols, math.ceil(cx + (left + width + margin) * h))
    pad = 0.25 if not t.text.isascii() or "(" in t.text else 0.15
    y0 = max(0, math.floor(cy - (1 + pad - ay) * h))
    y1 = min(fit.grid.rows, math.ceil(cy + (ay + pad) * h))
    if x1 <= x0 or y1 <= y0:
        return False
    region = _isolated(fit.ink[y0:y1, x0:x1])
    if region is None:
        return False
    x, y, stem = region
    weight = stem / h
    if weight > 0.18:
        return False
    cols = np.unique(x)
    a, b = (cols[0] + x0 - cx) / h, (cols[-1] + 1 + x0 - cx) / h
    if (len(t.text) > 1 and not 0.5 * width < b - a < 1.65 * width) or abs(
        (a + b) / 2 - (left + width / 2)
    ) > max(width * 0.23, 0.35):
        return False
    large = (
        h >= 32
        and not drafting
        and t.font == "dotum.ttf"
        and any(c.isascii() for c in t.text)
        and bool(re.fullmatch(r"[A-Z0-9가-힣-]+", t.text))
    )
    measured = _measure_cells(t, x, y, cols, h, width, x0 - cx, large)
    if measured is None:
        return False
    cells, caps, bars = measured
    top, bottom = (caps + y0 - cy) / h
    if abs(bottom - ay) > 0.2:
        return False
    cap = bottom - top
    bars = {
        i: (mid + y0 - cy) / h
        for i, mid in bars.items()
        if 0.32 < (bottom - (mid + y0 - cy) / h) / cap < 0.62
    }
    length = sum(step for _, step in cells)
    nominal = np.cumsum(advances) - 0.5 * np.array(advances) + left + 0.5 / h - 0.03
    shifts = np.abs(np.array([p for p, _ in cells]) - nominal)
    # A matching centre and total length can hide large shifts of the
    # individual stems. Open bowls and diagonal legs are less reliable
    # indicators of advance in a different face.
    moved_edge = large and any(
        (shift + abs(step - 1.05 * advance) / 2) * h > 2
        for c, (_, step), shift, advance in zip(t.text, cells, shifts, advances)
        if c not in "CGRS"
    )
    shift = np.max(shifts)
    # Keep the normal layout when substitution alone can account for
    # the difference. Proportional faces have more variable advances.
    baseline_shift = abs(bottom - ay - 0.5 / h + 0.01)
    if re.fullmatch(r"[가-힣]{2,}", t.text) and shift < 0.095 and baseline_shift < 0.08:
        return False
    tolerance = 0.2 if t.font == "Dotum.ttf" else 0.055
    if (
        not bars
        and not moved_edge
        and shift <= tolerance
        and baseline_shift <= tolerance
        and abs(length - width * (1 if drafting else 1.05)) <= 0.08 * len(cells)
        and weight >= 0.04
    ):
        return False
    attrs.update(
        {
            "font-weight": _weight(weight),
            "text-anchor": "middle",
            "dominant-baseline": "alphabetic",
            "data-preview-fit": "live",
            "lengthAdjust": "spacingAndGlyphs",
            "textLength": _n(100 * length),
            "y": _n(100 * bottom),
        }
    )
    attrs["style"] += ";font-size-adjust:cap-height " + _n(cap)
    node = SubElement(group, "text", attrs)
    if len(cells) == 1:
        node.set("x", _n(cells[0][0] * 100))
        node.text = t.text
    else:
        for i, (c, (pos, step)) in enumerate(zip(t.text, cells)):
            span = SubElement(
                node,
                "tspan",
                x=_n(100 * pos),
                textLength=_n(100 * step),
                lengthAdjust="spacingAndGlyphs",
            )
            span.text = c
            if i in bars:
                # A live hyphen advances about 0.45 caps, with its centre
                # 3/8 cap above the baseline. Scale the font as well as
                # textLength for browsers that ignore textLength on spans.
                scale = min(2.25, max(1.0, step / (0.45 * cap)))
                span.set("font-size", _n(100 * scale))
                span.set("font-weight", _weight(weight / scale))
                span.set("y", _n(100 * (bars[i] + 0.375 * scale * cap)))
            elif i - 1 in bars:
                span.set("y", attrs["y"])
    return True
