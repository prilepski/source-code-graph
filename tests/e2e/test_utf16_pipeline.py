"""UTF-16 sources (old Windows tools saved scripts and pages as "Unicode") go through the whole pipeline: classified, read by the adapters, in the graph."""
from __future__ import annotations

import json

from legacy_graph import config, loader, orchestrator

FILES = {
    "db/schema.sql": b"\xff\xfe" + "CREATE TABLE dbo.Orders (Id int PRIMARY KEY, Total money)\r\nGO\r\n"
                                  "CREATE PROCEDURE dbo.GetOrder @Id int AS SELECT * FROM dbo.Orders WHERE Id = @Id\r\nGO\r\n".encode("utf-16-le"),
    "web/index.asp": '<%@ Language=VBScript %>\r\n<!--#include file="inc.asp"-->\r\n<%\r\nSet c = Server.CreateObject("ADODB.Connection")\r\n%>\r\n'.encode("utf-16-le"),
    "web/inc.asp": b"\xfe\xff" + "<%\r\nSub Helper()\r\nEnd Sub\r\n%>\r\n".encode("utf-16-be"),
}


def test_utf16_files_are_classified_read_and_linked(tmp_path):
    repo = tmp_path / "src" / "r"
    for rel, data in FILES.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    cfgp = tmp_path / "config.json"
    cfgp.write_text(json.dumps({"version": 1, "output": {"dir": str(tmp_path / "out"), "keep_intermediate": True},
                                "repositories": [{"name": "r", "path": str(repo)}],
                                "adapters": [{"builtin": "tsql"}, {"builtin": "vb6-asp"}]}), encoding="utf-8")
    res = orchestrator.run_build(config.load_config(cfgp))
    assert res.assembled.rejections == []
    con = loader.open_readonly(res.layout.db)
    try:
        files = {r[0] for r in con.execute("SELECT name FROM v_nodes WHERE label='File'")}
        keys = {r[0] for r in con.execute("SELECT key FROM v_nodes")}
        edges = set(con.execute("SELECT rel, src_key, dst_key FROM v_edges_named"))
    finally:
        con.close()
    assert files == {"schema.sql", "index.asp", "inc.asp"}
    assert {"sqltable:_.dbo.orders", "sqlproc:_.dbo.getorder"} <= keys                       # UTF-16 with a byte-order mark
    assert ("INCLUDES", "asp:r/web/index.asp", "aspinc:r/web/inc.asp") in edges            # UTF-16 without one, and big endian
    assert ("READS", "sqlproc:_.dbo.getorder", "sqltable:_.dbo.orders") in edges
    assert "com:adodb.connection" in keys
