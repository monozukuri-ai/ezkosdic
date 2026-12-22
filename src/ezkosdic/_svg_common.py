"""Basic serialization shared by SVG geometry and labels."""

import math
import re


def _n(n: float) -> str:
    if not math.isfinite(n):
        raise ValueError("Non-finite SVG coordinate")
    return format(n, ".15g") if n else "0"


def _xy(p: tuple[float, float]) -> str:
    return f"{_n(p[0])} {_n(p[1])}"


def _safe(s: str) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "\ufffd", s)
