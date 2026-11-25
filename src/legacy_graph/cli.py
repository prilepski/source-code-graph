"""Command line: `legacy-graph build --config FILE`, `legacy-graph validate-config --config FILE`, `legacy-graph mcp (--config FILE | --out DIR)`."""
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
    m = sub.add_parser("mcp", help="serve a built graph to MCP clients over stdio (read-only)")
    src = m.add_mutually_exclusive_group(required=True)
    src.add_argument("--config", help="the build configuration; the database is read from its output.dir")
    src.add_argument("--out", help="a built output directory (the output.dir of a build)")
    m.add_argument("--immutable", action="store_true", help="open the database with immutable=1 (for a read-only share; the file must not change while serving)")
    from .llmlink.cli import add_llm_parser, run_llm            # Phase 9 stage 1: the `llm` command group (no model is called)
    add_llm_parser(sub)
    args = ap.parse_args(argv)

    if args.cmd == "mcp":
        return _serve_mcp(args)
    if args.cmd == "llm":
        return run_llm(args)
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


def _serve_mcp(args) -> int:
    """stdout belongs to the protocol: every message here goes to stderr. The server only reads; it writes no file."""
    from .query import DatabaseError, GraphStore, QueryEngine
    from .mcp import serve_stdio
    try:
        out = load_config(args.config).output.dir if args.config else args.out
    except ConfigError as e:
        print(e, file=sys.stderr)
        return EXIT_CONFIG
    try:
        engine = QueryEngine(GraphStore.from_output_dir(out, immutable=args.immutable))
    except DatabaseError as e:
        print(f"cannot serve: {e}", file=sys.stderr)
        return EXIT_BUILD_FAILED
    serve_stdio(engine)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
