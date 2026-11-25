"""Command line: `legacy-graph build --config FILE`, `legacy-graph validate-config --config FILE`, `legacy-graph mcp (--config FILE | --out DIR)`,
`legacy-graph serve (--config FILE | --out DIR)`, `legacy-graph status (--config FILE | --out DIR)`."""
from __future__ import annotations

import argparse
import json
import logging
import sys

from . import __version__
from .config import ConfigError, load_config
from .output import OutputError
from .loader import LoadError
from .orchestrator import BuildError, run_build

EXIT_OK, EXIT_BUILD_FAILED, EXIT_CONFIG = 0, 1, 2


def build_parser() -> argparse.ArgumentParser:
    """The whole command line. A function of its own so that the documentation test can walk every subcommand and flag."""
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
    m.add_argument("--require-version", help="refuse to start unless the installed legacy-graph is this version (written into mcp/mcp.json to pin the package)")
    sv = sub.add_parser("serve", help="serve the viewer (a local, read-only web page and JSON API over a built graph)")
    ssrc = sv.add_mutually_exclusive_group(required=True)
    ssrc.add_argument("--config", help="the build configuration; the graph is read from its output.dir")
    ssrc.add_argument("--out", help="a built output directory (the output.dir of a build)")
    sv.add_argument("--host", default="127.0.0.1", help="address to bind (default 127.0.0.1: this machine only; anything else exposes the graph to the network and prints a warning)")
    sv.add_argument("--port", type=int, default=8765, help="port (default 8765; 0 picks a free one)")
    sv.add_argument("--immutable", action="store_true", help="open the database with immutable=1 (for a read-only share; the file must not change while serving)")
    sv.add_argument("--open", action="store_true", help="open the page in the default browser")
    sv.add_argument("-v", "--verbose", action="store_true", help="log one line per request to stderr")
    st = sub.add_parser("status", help="print what a built output directory holds (manifest summary, content hash); exit code 2 when it is missing or inconsistent")
    stsrc = st.add_mutually_exclusive_group(required=True)
    stsrc.add_argument("--config", help="the build configuration; the output is read from its output.dir")
    stsrc.add_argument("--out", help="a built output directory (the output.dir of a build)")
    st.add_argument("--json", action="store_true", help="print the summary as one JSON object on stdout")
    from .llmlink.cli import add_llm_parser            # Phase 9 stage 1: the `llm` command group (no model is called)
    add_llm_parser(sub)
    return ap


def main(argv: list[str] | None = None) -> int:
    from .llmlink.cli import run_llm
    args = build_parser().parse_args(argv)

    if args.cmd == "mcp":
        return _serve_mcp(args)
    if args.cmd == "serve":
        return _serve_viewer(args)
    if args.cmd == "status":
        return _status(args)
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


def _status(args) -> int:
    """Read-only. Exit 0 when the output holds a complete, consistent build, 2 when it is missing or corrupt (a script can branch on it)."""
    from .status import StatusError, read_status, render
    try:
        out = load_config(args.config).output.dir if args.config else args.out
    except ConfigError as e:
        print(e, file=sys.stderr)
        return EXIT_CONFIG
    try:
        st = read_status(out)
    except StatusError as e:
        print(f"status: {e}", file=sys.stderr)
        if args.json:
            print(json.dumps({"status": "error", "reason": str(e)}))
        return EXIT_CONFIG
    print(json.dumps(st, indent=2, sort_keys=True) if args.json else render(st))
    return EXIT_OK


def _serve_mcp(args) -> int:
    """stdout belongs to the protocol: every message here goes to stderr. The server only reads; it writes no file."""
    from .query import DatabaseError, GraphStore, QueryEngine
    from .mcp import serve_stdio
    if args.require_version and args.require_version != __version__:
        print(f"cannot serve: this is legacy-graph {__version__}, but version {args.require_version} was required (mcp/mcp.json pins the version the graph was built with)",
              file=sys.stderr)
        return EXIT_CONFIG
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


def _serve_viewer(args) -> int:
    """Copy the viewer bundle into <output.dir>/viewer/, open the graph (an incompatible database is refused here) and serve until interrupted."""
    from .query import DatabaseError
    from .viewer import install_viewer
    from .viewer.server import is_loopback, make_server
    try:
        out = load_config(args.config).output.dir if args.config else args.out
    except ConfigError as e:
        print(e, file=sys.stderr)
        return EXIT_CONFIG
    try:
        install_viewer(out)
        server = make_server(out, args.host, args.port, immutable=args.immutable, verbose=args.verbose)
    except (DatabaseError, OutputError) as e:
        print(f"cannot serve: {e}", file=sys.stderr)
        return EXIT_BUILD_FAILED
    except OSError as e:
        print(f"cannot serve: {e.strerror or e} (host {args.host!r}, port {args.port})", file=sys.stderr)
        return EXIT_BUILD_FAILED
    if not is_loopback(args.host):
        print(f"WARNING: bound to {args.host}: anyone who can reach this address can read the graph (source paths, snippets, structure). There is no authentication.",
              file=sys.stderr)
    print(f"serving {out} at {server.url}  (read-only; Ctrl+C to stop)", file=sys.stderr)
    if args.open:
        import webbrowser
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
