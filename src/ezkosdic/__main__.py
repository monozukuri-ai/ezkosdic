"""Command-line interface for inspecting and exporting KOSDIC drawings."""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from enum import Enum
from pathlib import Path
from typing import Any

from . import (
    DXFResult,
    Enumeration,
    IRResult,
    Literal,
    Marker,
    Reference,
    __version__,
    inspect,
    readfile,
)


def _encode(value: Any) -> Any:
    if isinstance(value, Reference):
        return {"reference": value.id}
    if isinstance(value, Enumeration):
        return {"enumeration": value.value}
    if isinstance(value, Marker):
        return {"marker": value.value}
    if isinstance(value, Literal):
        return {value.kind: value.text}
    if dataclasses.is_dataclass(value):
        fields = {f.name: getattr(value, f.name) for f in dataclasses.fields(value)}
        if hasattr(value, "kind"):
            fields["kind"] = value.kind
        return fields
    if isinstance(value, Enum):
        return value.value
    raise TypeError(type(value).__name__)


def _json(value: Any) -> bytes:
    return (
        json.dumps(
            value, default=_encode, ensure_ascii=False, allow_nan=False, indent=2
        )
        + "\n"
    ).encode()


def _font_pair(spec: str) -> tuple[str, str]:
    source, sep, target = spec.partition("=")
    if not sep or not source.strip() or not target.strip():
        raise argparse.ArgumentTypeError("Expected SOURCE=TARGET")
    return source, target


def _viewer_size(spec: str) -> tuple[int, int]:
    w, _, h = spec.lower().partition("x")
    try:
        return int(w), int(h)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Expected WIDTHxHEIGHT in pixels") from exc


def _parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="ezkosdic", description=__doc__)
    cli.add_argument("--version", action="version", version=__version__)
    commands = cli.add_subparsers(dest="command", required=True)
    actions = {
        "inspect": "Read header metadata, optionally checking the full reference graph",
        "entity": "Print one STEP instance as JSON",
        "stp": "Save the expanded, unmodified STEP bytes",
        "preview": "Save the embedded thumbnail as PNG",
        "drawing": "Export placed drawing primitives as JSON",
        "svg": "Write a standalone SVG preview of one sheet",
        "ir": "Export a CAD 2D IR document",
        "dxf": "Write a DXF with the optional cad2d-ir package",
    }
    for cmd, help_text in actions.items():
        p = commands.add_parser(cmd, help=help_text)
        p.add_argument("input", type=Path)
        if cmd == "inspect":
            p.add_argument(
                "--full", action="store_true", help="Check DATA and references too"
            )
        if cmd == "entity":
            p.add_argument("id", type=int)
        p.add_argument(
            "-o",
            "--output",
            type=Path,
            required=cmd in {"stp", "preview", "dxf", "svg"},
        )
        p.add_argument(
            "--force", action="store_true", help="Replace an existing output"
        )
        p.add_argument("--encoding", choices=("auto", "utf-8", "cp949"), default="auto")
        p.add_argument(
            "--recover",
            action="store_true",
            help="Keep unresolved references and report them",
        )
        if cmd in {"drawing", "ir", "dxf", "svg"}:
            p.add_argument(
                "--no-clip", action="store_true", help="Ignore camera masks on paper"
            )
            if cmd != "svg":
                spaces = (
                    ["model", "paper"]
                    if cmd == "drawing"
                    else ["model", "paper", "layout"]
                )
                p.add_argument(
                    "--space",
                    choices=spaces,
                    default="model",
                    help="Model, flattened paper or native paper layouts",
                )
                p.add_argument(
                    "--stroke-mode",
                    choices=["centerline", "mask", "outline"],
                    default="centerline" if cmd == "drawing" else "mask",
                    help="Trim wide centrelines, retain spatial filters, or outline solid widths on paper",
                )
                p.add_argument(
                    "--clip-tolerance",
                    type=float,
                    help="Maximum error for sampled clipping boundaries in paper units",
                )
            p.add_argument("--sheet", type=int, help="Sheet instance id")
            p.add_argument("--view", type=int, help="View instance id")
        if cmd == "svg":
            framing = p.add_mutually_exclusive_group()
            framing.add_argument(
                "--preview-window",
                action="store_true",
                help="Use the saved KOSCAD !DP viewing rectangle for vector output",
            )
            framing.add_argument(
                "--preview-fit",
                action="store_true",
                help="Fit vector display parameters to the saved KOSCAD thumbnail (preview extra)",
            )
            framing.add_argument(
                "--viewer-size",
                metavar="WIDTHxHEIGHT",
                type=_viewer_size,
                help="Fit the sheet to the KOSDIC Viewer window in pixels",
            )
            p.add_argument(
                "--viewer-font",
                type=Path,
                metavar="FILE",
                help="Draw character outlines from this local font with --viewer-size",
            )
            p.add_argument(
                "--font-index",
                type=int,
                help="Zero-based face index of --viewer-font (default 0)",
            )
            p.add_argument(
                "--viewer-text",
                action="store_true",
                help="Approximate KOSDIC Viewer TrueType placement for live labels",
            )
            p.add_argument(
                "--shx-font",
                type=Path,
                action="append",
                metavar="FILE",
                help="Draw with a local KOSDIC SHX. Repeat for the Korean BIGFONT",
            )
        if cmd in {"svg", "ir", "dxf"}:
            p.add_argument(
                "--font-map",
                metavar="SOURCE=TARGET",
                type=_font_pair,
                action="append",
                help="Replace one font with a local family (SVG) or file name (IR/DXF). Repeatable",
            )
        if cmd == "drawing":
            p.add_argument("--include-hidden", action="store_true")
        if cmd in {"ir", "dxf"}:
            p.add_argument(
                "--flatten", action="store_true", help="Expand symbol insertions"
            )
        if cmd == "dxf":
            p.add_argument(
                "--native-annotations",
                action="store_true",
                help="Write editable dimensions and leader paths where supported",
            )
        if cmd == "ir":
            p.add_argument(
                "--no-validate", action="store_true", help="Skip optional IR validation"
            )
    return cli


def _convert(args: argparse.Namespace) -> bytes:
    cmd = args.command
    if cmd == "inspect" and not args.full:
        return _json(
            inspect(args.input, strict=not args.recover, encoding=args.encoding)
        )
    doc = readfile(
        args.input,
        strict=not args.recover,
        preview=cmd in ("preview", "inspect")
        or (cmd == "svg" and (args.preview_window or args.preview_fit)),
        encoding=args.encoding,
    )
    if cmd == "inspect":
        return _json(doc.info)
    if cmd == "entity":
        return _json(doc.entity(args.id))
    if cmd == "stp":
        return doc.stp_bytes
    if cmd == "preview":
        png = doc.preview_png()
        if png is None:
            raise ValueError("No decodable embedded preview")
        return png
    if cmd == "svg":
        return doc.to_svg(
            sheet_id=args.sheet,
            view_id=args.view,
            clip=not args.no_clip,
            font_map=dict(args.font_map or ()),
            shx_fonts=args.shx_font or (),
            viewer_text=args.viewer_text,
            viewer_size=args.viewer_size,
            preview_window=args.preview_window,
            preview_fit=args.preview_fit,
            viewer_font=(args.viewer_font, args.font_index or 0)
            if args.viewer_font is not None
            else None,
        ).encode()
    if cmd == "drawing":
        return _json(
            doc.to_drawing(
                sheet_id=args.sheet,
                view_id=args.view,
                include_hidden=args.include_hidden,
                space=args.space,
                clip=not args.no_clip,
                clip_tolerance=args.clip_tolerance,
                stroke_mode=args.stroke_mode,
            )
        )
    opts = {
        "sheet_id": args.sheet,
        "view_id": args.view,
        "preserve_blocks": not args.flatten,
        "font_map": dict(args.font_map or ()),
        "space": args.space,
        "clip": not args.no_clip,
        "clip_tolerance": args.clip_tolerance,
        "stroke_mode": args.stroke_mode,
    }
    result: IRResult | DXFResult
    if cmd == "ir":
        result = doc.to_ir(**opts, validate=not args.no_validate)
        output = _json(result.document)
    else:
        result = doc.to_dxf(**opts, native_annotations=args.native_annotations)
        output = result.data
        for message in result.warnings:
            print(message, file=sys.stderr)
    for issue in result.diagnostics:
        source = "" if issue.entity_id is None else f" #{issue.entity_id}"
        print(f"{issue.code}{source}  {issue.message}", file=sys.stderr)
    print(json.dumps(dataclasses.asdict(result.statistics)), file=sys.stderr)
    return output


def main(argv: list[str] | None = None) -> int:
    cli = _parser()
    args = cli.parse_args(argv)
    try:
        if args.output and args.output.exists() and args.input.samefile(args.output):
            raise ValueError("Input and output must be different files")
        if args.command == "svg" and args.shx_font:
            from ._shx import check_output

            check_output(args.output, args.shx_font)
        if args.command == "svg":
            if args.viewer_font is not None:
                from ._fonts import check_viewer_output

                check_viewer_output(args.output, args.viewer_font)
            elif args.font_index is not None:
                raise ValueError("--font-index requires --viewer-font")
        data = _convert(args)
        if args.output is None:
            sys.stdout.buffer.write(data)
        else:
            with args.output.open("wb" if args.force else "xb") as fp:
                fp.write(data)
    except (ValueError, OSError, ImportError, KeyError, OverflowError) as exc:
        print(f"ezkosdic: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
