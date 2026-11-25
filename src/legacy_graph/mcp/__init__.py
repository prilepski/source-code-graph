"""MCP server (design doc 9): a thin, read-only stdio layer over the shared query library."""
from .server import Server, serve_stdio
from .tools import BY_NAME, TOOLS

__all__ = ["Server", "serve_stdio", "TOOLS", "BY_NAME"]
