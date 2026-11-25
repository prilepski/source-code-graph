"""The local viewer (design doc 9.6): a read-only HTTP API over the query library and a static Cytoscape.js frontend, `legacy-graph serve`."""
from .assets import install_viewer
from .mcpconfig import write_mcp_config

__all__ = ["install_viewer", "write_mcp_config"]
