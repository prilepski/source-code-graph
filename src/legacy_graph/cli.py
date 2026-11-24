"""Command line: `legacy-graph build --config FILE`, `legacy-graph validate-config --config FILE`."""
from __future__ import annotations

import argparse
import logging
import sys

from . import __version__
from .config import ConfigError, load_config
from .output import OutputError
from .loader import LoadError
from .orchestrator import BuildError, run_build

EXIT_OK, EXIT_BUILD_FAILED, EXIT_CONFIG = 0, 1, 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="legacy-graph", description="Build a portable SQLite code graph.")
    ap.add_argument("--version", action="version", version=f"legacy-graph {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="classify, run adapters, assemble and load the graph")
    b.add_argument("--config", required=True)
    b.add_argument("--keep-intermediate", action="store_true", help="keep work/ (intermediate JSONL) after a successful build")
    b.add_argument("-v", "--verbose", action="store_true")
    v = sub.add_parser("validate-config", help="check the configuration file and exit")
    v.add_argument("--config", required=True)
    args = ap.parse_args(argv)

    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(e, file=sys.stderr)
        return EXIT_CONFIG
    if args.cmd == "validate-config":
        print(f"configuration OK: {len(cfg.repositories)} repositories, output {cfg.output.dir}")
        return EXIT_OK

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(message)s")
    if args.keep_intermediate:
        from dataclasses import replace
        cfg = replace(cfg, output=replace(cfg.output, keep_intermediate=True))
    try:
        res = run_build(cfg)
    except (BuildError, OutputError, LoadError) as e:
        print(f"build failed: {e}", file=sys.stderr)
        return EXIT_BUILD_FAILED
    c = res.manifest["counts"]
    print(f"built {res.layout.db}: {c['nodes']:,} nodes, {c['edges']:,} edges, {c['rejected']:,} rejected records "
          f"in {res.timings['total']:.1f}s")
    if c["rejected"]:
        print(f"see {res.layout.reports / 'rejected.jsonl'}", file=sys.stderr)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
