"""`<output.dir>/mcp/mcp.json`: a ready-to-use MCP client configuration for `legacy-graph mcp` (design doc 9.4, Phase 6b).

The file is the standard `mcpServers` shape (Claude Code, Claude Desktop and other clients read it as is). It names the output directory by absolute path and
pins the package version the graph was built with: `--require-version` makes the server refuse to start under a different version of the tool. It holds no
secret and no environment: the server needs none.
"""
from __future__ import annotations

import json
from pathlib import Path

from .. import __version__
from ..output import MARKER, OutputError, atomic_write_text

SERVER_NAME = "legacy-graph"


def mcp_config(out_dir: Path | str, version: str = __version__) -> dict:
    return {"mcpServers": {SERVER_NAME: {"command": "legacy-graph", "args": ["mcp", "--out", str(Path(out_dir).resolve()), "--require-version", version]}}}


def write_mcp_config(out_dir: Path | str) -> Path:
    root = Path(out_dir)
    if not (root / MARKER).is_file():
        raise OutputError(f"{root} has no {MARKER} marker: it is not an output directory of this tool, so mcp/mcp.json is not written into it")
    path = root / "mcp" / "mcp.json"
    atomic_write_text(path, json.dumps(mcp_config(root), indent=2) + "\n")
    return path
