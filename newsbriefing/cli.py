from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from newsbriefing.config import (
    DEFAULT_CONFIG,
    ConfigurationError,
    initialize_config,
    load_config,
    load_key_file,
    store_secret,
)
from newsbriefing.reports import best_report, newest_report, open_file
from newsbriefing.service import generate_briefing


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Create a configurable personal news briefing")
    parser.add_argument("--config", type=Path, help="path to a TOML configuration file")
    parser.add_argument("--init-config", action="store_true", help="create a private starter config")
    parser.add_argument(
        "--store-gemini-key",
        action="store_true",
        help="securely save a Gemini API key in the OS credential store",
    )
    parser.add_argument("--gui", action="store_true", help="open the desktop interface")
    parser.add_argument("--open", action="store_true", help="open today's report, building it if needed")
    parser.add_argument("--fresh", action="store_true", help="with --open, rebuild today's report")
    parser.add_argument("--latest", action="store_true", help="open the newest existing report")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.init_config:
        try:
            path = initialize_config(args.config)
        except ConfigurationError as exc:
            print(exc, file=sys.stderr)
            return 2
        print(f"Created {path}; edit it to add your topics and RSS feeds.")
        return 0

    if args.store_gemini_key:
        try:
            load_key_file()
            api_key = os.environ.get("GEMINI_API_KEY") or getpass.getpass(
                "Gemini API key (input hidden): "
            )
            if not api_key.strip():
                print("No API key supplied.", file=sys.stderr)
                return 2
            store_secret("GEMINI_API_KEY", api_key.strip())
        except ConfigurationError as exc:
            print(exc, file=sys.stderr)
            return 2
        print("Gemini API key stored in the OS credential store.")
        return 0

    if args.gui:
        try:
            from newsbriefing.gui import run_gui

            run_gui(args.config or DEFAULT_CONFIG)
        except (ConfigurationError, OSError) as exc:
            print(exc, file=sys.stderr)
            return 2
        return 0

    try:
        load_key_file()
        config = load_config(args.config)
    except ConfigurationError as exc:
        print(exc, file=sys.stderr)
        return 2

    if args.latest:
        path = newest_report(config.settings.output_dir)
        if not path:
            print(f"No existing report found in {config.settings.output_dir}")
            return 1
        print(f"Opening {path}")
        open_file(path)
        return 0

    result = generate_briefing(
        config,
        open_existing=args.open,
        fresh=args.fresh,
    )
    for warning in result.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    report_path = best_report(result.html_path.with_suffix(""))
    if args.open and report_path:
        print(f"Opening {report_path}")
        open_file(report_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
