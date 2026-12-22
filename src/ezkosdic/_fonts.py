"""Resolve KOSDIC font references without opening any file named by a drawing."""

from __future__ import annotations

import re
from collections.abc import Mapping
from os import PathLike
from pathlib import Path, PureWindowsPath
from typing import TypeAlias

ViewerFont: TypeAlias = str | PathLike[str] | tuple[str | PathLike[str], int]


def viewer_face(spec: ViewerFont) -> tuple[Path, int]:
    path, index = spec if isinstance(spec, tuple) else (spec, 0)
    if type(index) is not int or index < 0:
        raise ValueError("Expected a non-negative viewer font index")
    return Path(path), index


def check_viewer_output(path: Path, spec: ViewerFont) -> None:
    if path.exists() and path.samefile(viewer_face(spec)[0]):
        raise ValueError("The SVG output must differ from the viewer font")


# KOSDIC 1.2, General 3.2 refers to the Dotum face of the Gulim collection.
_COLLECTIONS = (
    ("gulim.ttc", "Dotum", "돋움"),
    ("gulim.ttc", "DotumChe", "돋움체"),
    ("gulim.ttc", "Gulim", "굴림"),
    ("gulim.ttc", "GulimChe", "굴림체"),
    ("batang.ttc", "Batang", "바탕"),
    ("batang.ttc", "BatangChe", "바탕체"),
    ("batang.ttc", "Gungsuh", "궁서"),
    ("batang.ttc", "GungsuhChe", "궁서체"),
)
_ALIASES = {
    key: (face, local)
    for _, face, local in _COLLECTIONS
    for key in (face.casefold(), local)
}
_ALIASES.update(
    {
        "malgun": ("Malgun Gothic", "맑은 고딕"),
        "nanumgothic": ("NanumGothic", "나눔고딕"),
        "nanummyeongjo": ("NanumMyeongjo", "나눔명조"),
    }
)
_DOTUM = _ALIASES["dotum"]
_KOREAN = (
    *_DOTUM,
    "Noto Sans CJK KR",
    "Noto Sans KR",
    "Malgun Gothic",
    "Apple SD Gothic Neo",
)
_MONO = ("DotumChe", "돋움체", "Noto Sans Mono CJK KR")
_SERIF = ("Batang", "바탕", "Noto Serif CJK KR", "Noto Serif KR")


def font_map_keys(mapping: Mapping[str, str] | None) -> dict[str, str]:
    """Use case-insensitive basenames. A target is a single family or file name."""
    out = {}
    for source, target in (mapping or {}).items():
        key = PureWindowsPath(source.strip()).name.casefold()
        value = target.strip()
        if (
            not key
            or not re.fullmatch(r"[\w +.-]+", value)
            or not re.search(r"\w", value)
        ):
            raise ValueError(
                "Expected a font mapping from a name to one family or file name"
            )
        out[key] = value
    return out


def substitute(font: str | None, fonts: Mapping[str, str]) -> str | None:
    name = PureWindowsPath(font or "").name
    return (
        fonts.get(name.casefold())
        or fonts.get(PureWindowsPath(name).stem.casefold())
        or fonts.get("*")
    )


def svg_family(font: str | None, *, explicit: bool = False) -> str:
    if explicit and font and font.casefold() in {"sans-serif", "monospace", "serif"}:
        return font.casefold()
    path = PureWindowsPath(font or "")
    # Only file extensions are removed. Names like "M PLUS 1p" or "DIN 1451"
    # need a CSS string because a family cannot contain a numeric identifier.
    value = path.name
    if path.suffix.casefold() in {".ttf", ".otf", ".ttc", ".otc", ".shx", ".fon"}:
        value = path.stem
    face = re.sub(r"[^\w +.-]", "", value).strip()
    key = face.casefold()
    first: tuple[str, ...]
    fallback: tuple[str, ...] = _KOREAN
    generic = "sans-serif"
    if not explicit and path.name.casefold() == "gulim.ttc":
        first = (*_DOTUM, "Gulim", "굴림")
    elif key in ("", "standard", "default", "sans-serif"):
        first = ()
    elif key in {"kosdices", "kosdiced", "kosdichs", "kosdichd", "monospace"}:
        first = _MONO
    elif key == "serif":
        first = _SERIF
    else:
        if not re.fullmatch(r"[^\W\d][\w-]*(?: [^\W\d][\w-]*)*", face) or key in {
            "inherit",
            "initial",
            "unset",
            "revert",
            "default",
        }:
            face = f"'{face}'"
        first = _ALIASES.get(key, (face,))
    # Keep the requested face's character width or serif style when the
    # original Windows collection is unavailable on the host.
    if first and first[0] in {"DotumChe", "GulimChe", "BatangChe", "GungsuhChe"}:
        fallback = _MONO
        generic = "monospace"
    elif first and first[0] in {"Batang", "Gungsuh", "NanumMyeongjo"}:
        fallback = _SERIF
        generic = "serif"
    return ", ".join(dict.fromkeys((*first, *fallback, generic)))


def dxf_fonts(font: str, *, explicit: bool = False) -> dict[str, str]:
    """Resolve a Korean collection face or a pair of KOSDIC stroke fonts."""
    # Collections need both a file name and a face in the STYLE xdata.
    # Respect an explicitly mapped file, even a standalone Dotum.ttf.
    key = font.casefold()
    if not explicit:
        # Match the SVG fallback when the drawing uses a generic preset.
        if key in {"standard", "default", "sans-serif", "gulim.ttc"}:
            key = "dotum"
        elif key == "monospace":
            key = "dotumche"
        elif key == "serif":
            key = "batang"
    if not (explicit and PureWindowsPath(font).suffix):
        for file, family, local in _COLLECTIONS:
            if key.removesuffix(".ttf") in (family.casefold(), local):
                return {"font": file, "family": family}

    # DXF STYLE uses group 3 for a single-byte font and 4 for its BIGFONT.
    # Keep the requested file name (including case) on the appropriate side.
    if match := re.fullmatch(r"kosdic([eh])([sd])\.shx", font, re.IGNORECASE):
        face, weight = match[1].upper(), match[2].upper()
        return {
            "font": font if face == "E" else f"KOSDICE{weight}.shx",
            "big_font": font if face == "H" else f"KOSDICH{weight}.shx",
        }
    return {"font": font} if font else {}
