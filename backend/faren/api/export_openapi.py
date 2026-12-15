"""Deterministic OpenAPI JSON exporter for FarenAI's FastAPI contract."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from faren.api.app import create_app

DEFAULT_OUTPUT_PATH: Path = Path("frontend/openapi.json")


def export_openapi_schema(output_path: Path = DEFAULT_OUTPUT_PATH) -> dict[str, Any]:
    """Export FarenAI's OpenAPI schema as sorted UTF-8 JSON without touching SQLite."""
    app = create_app(db_path=None)
    schema = app.openapi()

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    target.write_text(serialized, encoding="utf-8", newline="\n")
    return schema


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for ``python -m faren.api.export_openapi``."""
    parser = argparse.ArgumentParser(
        prog="faren.api.export_openapi",
        description="Export FarenAI's deterministic OpenAPI JSON schema without opening SQLite.",
    )
    parser.add_argument(
        "output_path",
        nargs="?",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help=f"Destination path for the OpenAPI JSON file (default: {DEFAULT_OUTPUT_PATH}).",
    )
    return parser


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for ``python -m faren.api.export_openapi``."""
    return build_parser().parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    """CLI entrypoint that writes FarenAI's deterministic OpenAPI schema to disk."""
    args = parse_args(argv)
    export_openapi_schema(args.output_path)


__all__ = [
    "DEFAULT_OUTPUT_PATH",
    "build_parser",
    "export_openapi_schema",
    "main",
    "parse_args",
]


if __name__ == "__main__":
    main()
