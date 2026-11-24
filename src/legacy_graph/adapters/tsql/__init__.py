"""T-SQL adapter (design doc section 3.4 and Phase 3): objects, columns, foreign keys, reads/writes/executes, SQLCMD includes.

Layers: lexer -> preprocess (GO batches, SQLCMD) -> scanner (token-based, always runs) -> optional sqlfluff confirmation ->
resolution against the objects defined in the repository -> JSONL. Run as `python -I -m legacy_graph.adapters.tsql`.
"""
ENGINE_VERSION = "1"
