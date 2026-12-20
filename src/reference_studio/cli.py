"""Modular CLI dispatcher for `ref-studio` subcommands."""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Callable

_SUBCOMMANDS: dict[str, tuple[str, str, str]] = {
    "serve": (
        "reference_studio.server",
        "cli_main",
        "Run the unified :8199 Depth Tagger + Act-Depth Review server.",
    ),
    "act-depth": (
        "reference_studio.act_depth",
        "cli_main",
        "Build or fill Act-Depth Review sidecars and manifests.",
    ),
    "triage": (
        "reference_studio.triage",
        "cli_main",
        "Run CPU-first hashing, framing, and sharpness plate triage.",
    ),
    "archive-rejects": (
        "reference_studio.archive",
        "cli_main",
        "Archive rejected plates out of active folders with full logs.",
    ),
    "organize": (
        "reference_studio.organize",
        "cli_main",
        "Organize Reference Library plates and rebuild reference_library.db.",
    ),
    "audit": (
        "reference_studio.audit",
        "cli_main",
        "Audit Reference Library metadata against Atlas profiles.",
    ),
    "coverage": ("reference_studio.coverage", "cli_main", "Report blueprint and profile coverage."),
    "validate": (
        "reference_studio.validator",
        "cli_main",
        "Validate Reference Library index, sidecars, and shoots.",
    ),
    "mine-profile": (
        "reference_studio.mine_profile",
        "cli_main",
        "Mine lane_review comma lines into plate.json beside 10_dup_clean stills.",
    ),
    "file-profile": (
        "reference_studio.profile_filing",
        "cli_main",
        "File Atlas profile stills from plate.json into catalog/acts plates.",
    ),
    "identity-check": (
        "reference_studio.identity_check",
        "cli_main",
        "Rank an unknown gallery against Atlas profiles on CPU.",
    ),
    "ingest-shoot": (
        "reference_studio.ingest",
        "cli_main",
        "Register an existing shoot directory with the Reference Library.",
    ),
}


def _load_handler(module_name: str, attr: str) -> Callable[[list[str] | None], int]:
    mod = importlib.import_module(module_name)
    return getattr(mod, attr)


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="ref-studio",
        description="Chromatic_Reference_Studio CLI for Reference Library curation and :8199 UI.",
        add_help=False,
    )
    sub = parser.add_subparsers(dest="command")
    for name, (_, _, help_text) in _SUBCOMMANDS.items():
        sub.add_parser(name, help=help_text, add_help=False)

    if not raw or raw[0] in ("-h", "--help"):
        help_parser = argparse.ArgumentParser(
            prog="ref-studio",
            description=(
                "Chromatic_Reference_Studio CLI for Reference Library curation and :8199 UI."
            ),
        )
        help_sub = help_parser.add_subparsers(dest="command")
        for name, (_, _, help_text) in _SUBCOMMANDS.items():
            help_sub.add_parser(name, help=help_text)
        help_parser.print_help()
        return 0

    cmd_name = raw[0]
    rest = raw[1:]
    if cmd_name not in _SUBCOMMANDS:
        parser.print_help()
        print(f"\nUnknown subcommand: {cmd_name!r}", file=sys.stderr)
        return 2

    mod_name, attr, _ = _SUBCOMMANDS[cmd_name]
    try:
        handler = _load_handler(mod_name, attr)
    except ModuleNotFoundError as exc:
        print(f"Subcommand {cmd_name!r} is not yet installed/implemented ({exc}).", file=sys.stderr)
        return 2
    return int(handler(rest))


if __name__ == "__main__":
    raise SystemExit(main())
