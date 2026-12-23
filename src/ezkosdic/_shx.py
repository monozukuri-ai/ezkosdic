"""Optional KOSDIC vector lettering from explicitly supplied local SHX files."""

from __future__ import annotations

import math
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from os import PathLike
from pathlib import Path
from typing import Any, TypeAlias

ShxFonts: TypeAlias = str | PathLike[str] | Sequence[str | PathLike[str]]

_BIGFONT = b"AutoCAD-86 bigfont 1.0\r\n\x1a"
_MAX_BYTES = 8 * 1024 * 1024


def _paths(files: ShxFonts) -> Sequence[str | PathLike[str]]:
    return (files,) if isinstance(files, (str, PathLike)) else files


def check_output(path: Path, fonts: ShxFonts) -> None:
    """Protect the supplied font files, including aliases of the output."""
    if path.exists() and any(path.samefile(p) for p in _paths(fonts)):
        raise ValueError("The SVG output must differ from the input SHX files")


def _bigfont(data: bytes) -> tuple[int, dict[int, bytes]]:
    # KOSDICHS/HD use a sparse index of two-byte Korean character codes
    # with absolute file offsets, not the consecutive records of ES/ED.
    start = len(_BIGFONT)
    stride, count, ranges = struct.unpack_from("<HHH", data, start)
    start += 6 + 4 * ranges
    end = start + count * stride
    if stride != 8 or end > len(data):
        raise ValueError("Invalid BIGFONT index")
    records = {}
    remaining = len(data) - end
    for code, length, offset in struct.iter_unpack("<HHI", data[start:end]):
        if not length:
            continue
        remaining -= length
        if (
            offset < end
            or offset + length > len(data)
            or remaining < 0
            or code in records
        ):
            raise ValueError("Invalid BIGFONT glyph range")
        records[code] = data[offset : offset + length]
    header = records.pop(0, b"").partition(b"\0")[2]
    if len(header) < 4 or not header[0] or not records:
        raise ValueError("Missing BIGFONT cap height or character records")
    return header[0], records


@dataclass(frozen=True)
class Glyph:
    """Path and measurements along the writing direction in cap heights."""

    path: str
    advance: float
    ink_end: float
    samples: tuple[tuple[float, float], ...] = ()
    columns: tuple[float, float, str, str] | None = None


def _columns(ink: Any, path: str, height: int) -> tuple[float, float, str, str] | None:
    """Partition whole pen strokes at the widest clear vertical gap."""
    extents = []
    for part in ink.sub_paths():
        xs = [p.x / height for p in part.control_vertices()]
        if xs:
            extents.append((min(xs), max(xs)))
    # Every move emitted below starts a new, absolute SVG subpath.
    paths = path[1:].split("M")
    if len(paths) != len(extents) or len(paths) < 2:
        return None
    ordered = sorted(zip(extents, paths))
    right = ordered[0][0][1]
    gap = 0.0
    for i, ((a, b), _) in enumerate(ordered[1:], 1):
        if a - right > gap:
            gap, left_edge, right_edge, split = a - right, right, a, i
        right = max(right, b)
    if not gap:
        return None
    left = "".join("M" + d for _, d in ordered[:split])
    return left_edge, right_edge, left, "".join("M" + d for _, d in ordered[split:])


def _samples(path: Any, height: int) -> tuple[tuple[float, float], ...]:
    """Sample the centreline before applying a preview label's placement."""
    result: list[tuple[float, float]] = []
    for part in path.sub_paths():
        for a, b in pairwise(part.approximate(segments=8)):
            steps = min(128, max(1, math.ceil(a.distance(b) * 32 / height)))
            if len(result) + steps > 512:
                return ()
            for j in range(steps):
                point = a.lerp(b, (j + 0.5) / steps)
                result.append((point.x / height, point.y / height))
    return tuple(result)


def _glyph(
    codes: Sequence[int],
    height: int,
    shear: float,
    stacked: bool,
    screen: bool = False,
    xscale: float = 1.0,
    sample: bool = False,
) -> Glyph | None:
    from ezdxf.fonts import shapefile
    from ezdxf.math import Matrix44
    from ezdxf.path import Curve3To, Curve4To, LineTo, MoveTo, bbox

    # The four KOSDIC fonts have self-contained glyphs. Do not follow
    # recursive sub-shapes from an arbitrary font file.
    def lookup(number: int) -> Sequence[int]:
        if number != -1:
            raise ValueError("SHX sub-shapes are not supported")
        return codes

    if not codes or len(codes) > 4096:
        raise ValueError("Invalid SHX glyph length")
    # Vertical SHX instructions (code 14) change both the glyph origin
    # and the next pen position. A horizontal-only font cannot supply these.
    if screen:
        from ._shx_screen import screen_glyph

        glyph = screen_glyph(lookup, stacked)
    else:
        glyph = shapefile.render_shapes([-1], lookup, stacked=stacked)
    along, across = (
        (-glyph.end.y, glyph.end.x) if stacked else (glyph.end.x, glyph.end.y)
    )
    advance = along / height * (1 if stacked else xscale)
    if (
        not math.isfinite(advance)
        or advance <= 0
        or not math.isclose(across, 0, abs_tol=1e-6)
    ):
        return None
    if not len(glyph):
        return Glyph("", advance, advance)

    def xy(p: Any) -> str:
        x, y = p.x / height * xscale, p.y / height
        if not math.isfinite(x) or not math.isfinite(y):
            raise ValueError("Non-finite SHX glyph coordinate")
        return f"{x:.9g} {y:.9g}"

    commands = list(glyph.commands())
    # A final pen-up move advances the cursor, but is not part of the ink.
    if isinstance(commands[-1], MoveTo):
        commands.pop()
    ink = glyph.to_path()
    if shear:
        m = Matrix44()
        m[1, 0] = shear
        ink = ink.transform(m)
    # Include extrema inside arcs and omit the final empty pen-up path.
    bounds = bbox(ink.sub_paths())
    if not bounds.has_data:
        return None
    ink_end = -bounds.extmin.y if stacked else bounds.extmax.x * xscale
    path = ["M" + xy(glyph.start)]
    for cmd in commands:
        if isinstance(cmd, MoveTo):
            path.append("M" + xy(cmd.end))
        elif isinstance(cmd, LineTo):
            path.append("L" + xy(cmd.end))
        elif isinstance(cmd, Curve3To):
            path.append(f"Q{xy(cmd.ctrl)} {xy(cmd.end)}")
        elif isinstance(cmd, Curve4To):
            path.append(f"C{xy(cmd.ctrl1)} {xy(cmd.ctrl2)} {xy(cmd.end)}")
    points = _samples(ink, height) if sample else ()
    data = "".join(path)
    columns = _columns(ink, data, height) if points else None
    return Glyph(data, advance, ink_end / height, points, columns)


class StrokeFonts:
    """Load at most one Latin SHX and one Korean BIGFONT for a single output."""

    def __init__(self, files: ShxFonts, *, screen: bool = False, sample: bool = False):
        try:
            from ezdxf.fonts import shapefile
        except ImportError as exc:
            raise ImportError("Install ezkosdic[shx] for SHX lettering") from exc
        self._latin: dict[int, Sequence[int]] = {}
        self._korean: dict[int, bytes] = {}
        self._screen = screen
        self._sample_budget = 512 if sample else 0
        self._cache: dict[tuple[str, float, bool, float], Glyph | None] = {}
        for filename in _paths(files):
            with Path(filename).open("rb") as f:
                data = f.read(_MAX_BYTES + 1)
            if len(data) > _MAX_BYTES:
                raise ValueError("SHX file is larger than 8 MiB")
            try:
                if data.startswith(_BIGFONT) and not self._korean:
                    self._k_height, self._korean = _bigfont(data)
                elif (
                    data.startswith(b"AutoCAD-86 shapes 1.0\r\n\x1a")
                    and not self._latin
                ):
                    font = shapefile.shx_load(data)
                    self._height = font.above
                    if not self._height or not font.shapes:
                        raise ValueError("Missing SHX cap height or character records")
                    self._latin = {i: s.data for i, s in font.shapes.items()}
                else:
                    raise ValueError("Expected one Latin SHX and/or one Korean BIGFONT")
            except (
                IndexError,
                ValueError,
                struct.error,
                shapefile.ShapeFileException,
            ) as exc:
                raise ValueError(
                    f"Invalid or unsupported SHX file {filename}: {exc}"
                ) from exc

    def _read(
        self, char: str, shear: float, stacked: bool, xscale: float
    ) -> Glyph | None:
        from ezdxf.fonts import shapefile

        # Sampling is optional, including when a large sheet exhausts the
        # thumbnail's registration budget. Scaled definitions only need ink.
        sample = self._sample_budget > 0 and not stacked and not shear and xscale == 1
        if sample:
            self._sample_budget -= 1
        if char.isascii() and ord(char) in self._latin:
            return _glyph(
                self._latin[ord(char)],
                self._height,
                shear,
                stacked,
                self._screen,
                xscale,
                sample,
            )
        try:
            code = int.from_bytes(char.encode("cp949"), "big")
        except UnicodeEncodeError:
            return None
        if code not in self._korean:
            return None
        _, codes = shapefile.parse_shx_data_record(self._korean[code])
        return _glyph(
            codes, self._k_height, shear, stacked, self._screen, xscale, sample
        )

    def get(
        self,
        char: str,
        shear: float = 0.0,
        *,
        stacked: bool = False,
        xscale: float = 1.0,
    ) -> Glyph | None:
        from ezdxf.fonts import shapefile

        key = (char, shear, stacked, xscale)
        if key not in self._cache:
            try:
                self._cache[key] = self._read(char, shear, stacked, xscale)
            except (
                ArithmeticError,
                IndexError,
                ValueError,
                shapefile.ShapeFileException,
            ) as exc:
                raise ValueError(f"Invalid SHX glyph for U+{ord(char):04X}") from exc
        return self._cache[key]
