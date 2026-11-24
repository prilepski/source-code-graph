"""codegraph adapter (design doc section 7, Phase 4): C#, VB.NET and JavaScript types, methods and their relationships.

codegraph (https://github.com/colbymchenry/codegraph, MIT) is a third-party Node tool: it parses source with tree-sitter and
writes a SQLite graph. This adapter runs it as a subprocess on a staging copy of the first-party files, reads its database
read-only, and maps it into this project's schema with assembly names from the Phase 2 project data. Run as
`python -I -m legacy_graph.adapters.codegraph`.
"""
ENGINE_VERSION = "1"
