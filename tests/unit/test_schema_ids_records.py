"""Schema, canonical IDs, JSONL contract and record validation."""
from __future__ import annotations

import json

import pytest

from legacy_graph import ids, jsonl, records, schema_def

S = schema_def.load_schema()


# ---------------- schema ----------------
def test_schema_loads_all_labels_and_relationships_from_the_design_doc():
    assert {"Repository", "File", "Table", "StoredProcedure", "DotnetMethod", "Vb6Class", "AspPage", "IbatisStatement",
            "ConfigSetting", "Pipeline"} <= set(S.labels)
    assert {"CONTAINS", "READS", "WRITES", "EXECUTES", "CALLS", "MAPS_TO", "FOREIGN_KEY_TO", "LIKELY_CALLS"} <= set(S.rels)
    assert S.origins == ("first-party", "vendor", "generated", "demo")


def test_likely_types_are_llm_only_and_nothing_else_is():
    assert {n for n, r in S.rels.items() if r.llm_only} == {"LIKELY_CALLS", "LIKELY_DEPENDS_ON"}


def test_every_relationship_has_endpoints_that_are_real_labels():
    for r in S.rels.values():
        assert r.from_labels and r.to_labels
        assert r.from_labels <= set(S.labels) and r.to_labels <= set(S.labels)


@pytest.mark.parametrize("rel,a,b,ok", [
    ("READS", "StoredProcedure", "Table", True),
    ("READS", "Table", "StoredProcedure", False),
    ("EXECUTES", "DotnetMethod", "StoredProcedure", True),
    ("EXECUTES", "DotnetMethod", "Table", False),
    ("MAPS_TO", "IbatisStatement", "StoredProcedure", True),
    ("HAS_COLUMN", "Table", "Column", True),
    ("CONTAINS", "Repository", "File", True),
    ("LIKELY_DEPENDS_ON", "Project", "Database", True),
])
def test_endpoint_rules(rel, a, b, ok):
    assert S.endpoints_allowed(rel, a, b) is ok


def test_id_prefixes_are_consistent_with_id_builders():
    assert ids.file_id("r", "a.sql").startswith(S.prefix("File") + ":")
    assert ids.sql_id("table", "t").startswith(S.prefix("Table") + ":")
    assert ids.sql_id("proc", "p").startswith(S.prefix("StoredProcedure") + ":")
    assert ids.sql_id("col", "t.c").startswith(S.prefix("Column") + ":")
    assert ids.com_id("A.B").startswith(S.prefix("ComComponent") + ":")
    assert ids.project_id("r", "p.csproj").startswith(S.prefix("Project") + ":")
    assert ids.repo_id("r").startswith(S.prefix("Repository") + ":")


# ---------------- ids ----------------
@pytest.mark.parametrize("kind,name,db,expected", [
    ("table", "Orders", None, "sqltable:_.dbo.orders"),
    ("table", "[dbo].[Orders]", None, "sqltable:_.dbo.orders"),
    ("table", "AQS.dbo.Orders", None, "sqltable:aqs.dbo.orders"),
    ("table", "AQS..Orders", None, "sqltable:aqs.dbo.orders"),
    ("table", "sales.Orders", "AQS", "sqltable:aqs.sales.orders"),
    ("proc", '"Sales"."usp_Get"', "AQS", "sqlproc:aqs.sales.usp_get"),
    ("view", "v", "db1", "sqlview:db1.dbo.v"),
    ("func", "fn", None, "sqlfunc:_.dbo.fn"),
    ("trigger", "trg", None, "sqltrigger:_.dbo.trg"),
    ("col", "Orders.[Order Id]", "AQS", "sqlcol:aqs.dbo.orders.order id"),
    ("col", "x.Orders.Id", None, "sqlcol:_.x.orders.id"),
    ("col", "d.x.Orders.Id", None, "sqlcol:d.x.orders.id"),
    ("db", "[AQS]", None, "sqldb:aqs"),
])
def test_sql_ids(kind, name, db, expected):
    assert ids.sql_id(kind, name, db=db) == expected


def test_sql_id_dots_inside_brackets_are_not_separators():
    assert ids.sql_id("table", "[my.schema].[my.table]") == "sqltable:_.my.schema.my.table"


@pytest.mark.parametrize("kind,name", [("table", "a.b.c.d"), ("col", "onlycolumn"), ("table", ""), ("bogus", "x")])
def test_sql_id_rejects_bad_names(kind, name):
    with pytest.raises(ids.IdError):
        ids.sql_id(kind, name)


def test_path_ids_normalise_and_carry_the_repo():
    assert ids.file_id("aqs", ".\\db\\Orders\\x.sql") == "file:aqs/db/Orders/x.sql"
    assert ids.file_id("aqs", "a//b/./c.cs") == "file:aqs/a/b/c.cs"
    assert ids.asp_id("aqs", "web/Default.asp") == "asp:aqs/web/Default.asp"
    assert ids.vb6_id("aqs", "vb/Lib.vbp", "Order") == "vb6:aqs/vb/Lib.vbp:Order"
    assert ids.file_id("a", "A.CS") != ids.file_id("a", "a.cs")          # case kept as on disk


def test_same_relative_path_in_two_repos_does_not_collide():
    assert ids.file_id("aqs", "src/x.cs") != ids.file_id("other", "src/x.cs")


@pytest.mark.parametrize("bad", ["../x", "a/../../x", ""])
def test_paths_cannot_escape(bad):
    with pytest.raises(ids.IdError):
        ids.file_id("aqs", bad)


@pytest.mark.parametrize("repo", ["AQS", "a b", "", "-x", "a/b"])
def test_repo_names_are_restricted(repo):
    with pytest.raises(ids.IdError):
        ids.repo_id(repo)


def test_shared_identities_have_no_repo_prefix():
    assert ids.com_id(" Lib.Class ") == "com:lib.class"
    assert ids.assembly_id("System.Data") == "assembly:system.data"          # assembly names are case-insensitive
    assert ids.typelib_id("{000204EF-0000-0000-C000-000000000046}") == "com:typelib:000204ef-0000-0000-c000-000000000046"
    with pytest.raises(ids.IdError):
        ids.typelib_id("not-a-guid")
    assert ids.ibatis_id("Orders", "GetById") == "ibatis:Orders.GetById"
    assert ids.svc_id("IOrderService", "Get") == "svc:IOrderService:Get"
    assert ids.dotnet_id("Aqs.Core", "Aqs.Orders.Svc.Get", "System.Int32") == "dotnet:aqs.core:Aqs.Orders.Svc.Get(System.Int32)"


# ---------------- jsonl ----------------
def test_jsonl_roundtrip_is_deterministic_and_lf_only(tmp_path):
    recs = [{"b": 1, "a": "é"}, {"z": [1, 2], "a": None}]
    p = tmp_path / "x.jsonl"
    assert jsonl.write_jsonl(p, recs) == 2
    raw = p.read_bytes()
    assert raw == '{"a":"é","b":1}\n{"a":null,"z":[1,2]}\n'.encode("utf-8")
    assert b"\r" not in raw
    assert [r for _, r in jsonl.read_jsonl(p)] == recs


def test_jsonl_errors_name_the_file_and_line(tmp_path):
    p = tmp_path / "bad.jsonl"
    p.write_text('{"a":1}\n\n{oops\n', encoding="utf-8")
    with pytest.raises(jsonl.JsonlError, match=r"bad\.jsonl:3: invalid JSON"):
        list(jsonl.read_jsonl(p))
    p.write_text("[1]\n", encoding="utf-8")
    with pytest.raises(jsonl.JsonlError, match="expected a JSON object"):
        list(jsonl.read_jsonl(p))


# ---------------- records ----------------
def node(**over):
    rec = {"type": "node", "id": "sqlproc:aqs.dbo.usp_getorder", "label": "StoredProcedure",
           "props": {"name": "usp_GetOrder", "schema": "dbo"}, "file": "aqs/db/usp_GetOrder.sql", "line": 1,
           "origin": "first-party", "producer": "tsql-sqlfluff@1.0"}
    rec.update(over)
    return rec


def edge(**over):
    rec = {"type": "edge", "rel": "READS", "from": "sqlproc:aqs.dbo.usp_getorder", "to": "sqltable:aqs.dbo.orders",
           "evidence": {"file": "aqs/db/usp_GetOrder.sql", "line": 14, "snippet": "FROM dbo.Orders o"},
           "evidence_class": "parser", "confidence": 1.0, "producer": "tsql-sqlfluff@1.0"}
    rec.update(over)
    return rec


REPOS = {"aqs"}


def test_valid_node_and_edge():
    assert records.validate_node(node(), S, REPOS) == []
    assert records.validate_edge(edge(), S, REPOS) == []


def test_origin_defaults_to_first_party_when_absent():
    n = node()
    del n["origin"]
    assert records.validate_node(n, S, REPOS) == []


@pytest.mark.parametrize("over,needle", [
    ({"label": "Nope"}, "unknown label"),
    ({"id": "sqltable:aqs.dbo.x"}, "must start with 'sqlproc:'"),
    ({"id": "sqlproc:"}, "must start with"),
    ({"id": ""}, "non-empty string"),
    ({"props": {}}, "props.name is required"),
    ({"props": "x"}, "props must be an object"),
    ({"origin": "mine"}, "origin must be one of"),
    ({"producer": "tsql"}, "name@version"),
    ({"file": "other/x.sql"}, "configured repository"),
    ({"file": "/abs/x.sql"}, "repository-qualified"),
    ({"file": "aqs\\x.sql"}, "forward-slash"),
    ({"file": "aqs/../x.sql"}, "repository-qualified"),
    ({"line": 0}, "positive integer"),
    ({"line": "3"}, "positive integer"),
    ({"extra": 1}, "unknown keys"),
    ({"type": "edge"}, "type must be 'node'"),
])
def test_invalid_nodes(over, needle):
    errs = records.validate_node(node(**over), S, REPOS)
    assert any(needle in e for e in errs), errs


def test_file_node_requires_path():
    n = node(id="file:aqs/a.sql", label="File", props={"name": "a.sql"})
    assert any("props.path is required" in e for e in records.validate_node(n, S, REPOS))
    n["props"]["path"] = "a.sql"
    assert records.validate_node(n, S, REPOS) == []


@pytest.mark.parametrize("over,needle", [
    ({"rel": "LOVES"}, "unknown relationship"),
    ({"from": ""}, "from must be"),
    ({"evidence_class": "magic"}, "evidence_class must be one of"),
    ({"confidence": 1.5}, "confidence must be"),
    ({"confidence": -0.1}, "confidence must be"),
    ({"confidence": True}, "confidence must be"),
    ({"confidence": "high"}, "confidence must be"),
    ({"producer": ""}, "name@version"),
    ({"evidence_class": "llm", "model": "m", "prompt_version": "1"}, "only allowed on LIKELY_"),
    ({"rel": "LIKELY_CALLS"}, "requires evidence_class 'llm'"),
    ({"evidence": {"file": "nope/x", "line": 1}}, "configured repository"),
    ({"evidence": {"line": 0}}, "positive integer"),
    ({"evidence": {"junk": 1}}, "unknown evidence keys"),
    ({"evidence": {"snippet": 3}}, "snippet must be a string"),
    ({"evidence": "x"}, "evidence must be an object"),
    ({"surprise": 1}, "unknown keys"),
])
def test_invalid_edges(over, needle):
    errs = records.validate_edge(edge(**over), S, REPOS)
    assert any(needle in e for e in errs), errs


def test_llm_edges_need_model_and_prompt_version():
    e = edge(rel="LIKELY_CALLS", evidence_class="llm", confidence=0.7)
    assert any("model is required" in x for x in records.validate_edge(e, S, REPOS))
    e.update(model="m-1", prompt_version="p-3")
    assert records.validate_edge(e, S, REPOS) == []


def test_evidence_is_optional():
    e = edge()
    del e["evidence"]
    assert records.validate_edge(e, S, REPOS) == []


def test_records_survive_a_json_roundtrip():
    assert json.loads(jsonl.dumps(node())) == node()
