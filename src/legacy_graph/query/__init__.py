"""Shared query library (design doc 9.5): the only code that reads the graph database.

The MCP server (and later the viewer API) call `QueryEngine`; traversal logic, trust filters and result envelopes live here once.

    engine = QueryEngine(GraphStore.from_output_dir(out_dir))
    engine.impact_of("sqltable:shop.dbo.orders", depth=3, trust={"min_confidence": 0.8})
"""
from .db import GraphStore, db_path_for
from .engine import QueryEngine
from .errors import DatabaseError, QueryError, Unresolved
from .trust import TrustFilter

__all__ = ["QueryEngine", "GraphStore", "TrustFilter", "QueryError", "DatabaseError", "Unresolved", "db_path_for"]
