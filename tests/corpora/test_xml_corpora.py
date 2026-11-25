"""The xml adapter on real, license-gated corpora: iBATIS.NET maps (SqlBatis) and WCF contracts (dotnet/wcf).

Floors and exact facts checked by hand on the pinned commits. Linking accuracy is measured in tests/ibatis-eval.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import fetch
from legacy_graph.adapters.xmlfiles import adapter


def run(tech: str, name: str, tmp: Path):
    c = fetch.fetch_technology(tech)
    st = adapter.run(name, c.path, tmp / name)
    rd = lambda n: [json.loads(x) for x in (tmp / name / n).read_text(encoding="utf-8").splitlines()]
    return st, rd("nodes.jsonl"), rd("errors.jsonl"), rd("unresolved.jsonl"), tmp / name, c


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["xml_ibatis"])
def test_ibatis_maps_configuration_and_secrets(tech, corpus_verdict, tmp_path):
    st, nodes, errors, unres, out, c = run(tech, "sb", tmp_path)
    assert st["map_files"] >= 120 and st["statements"] >= 250 and st["config_files"] >= 9
    assert st["statement_redefinitions"] > 100                                   # provider variants of the same statements
    kinds = {u["kind"] for u in unres}
    assert {"sql_read", "sql_write", "sql_exec", "ibatis_type_ref"} <= kinds
    assert sum(1 for u in unres if u["kind"] == "sql_exec" and u.get("declared")) >= 13
    assert [e["file"] for e in errors] == ["sb/test/SqlBatis.DataMapper.Test/test.config"]    # an empty file
    # the corpus has connection strings with passwords and a properties file holding them: none may reach the output
    blob = "".join(p.read_text(encoding="utf-8") for p in out.iterdir())
    assert "Password=" not in blob and "User Id=" not in blob and "Pwd=" not in blob
    for n in nodes:
        if n["label"] == "ConfigSetting":
            assert set(n["props"]) <= {"name", "section", "value", "provider", "server", "database", "integrated_security"}


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["xml_contracts"])
def test_wcf_contracts(tech, corpus_verdict, tmp_path):
    st, nodes, errors, unres, out, c = run(tech, "wcf", tmp_path)
    assert st["wsdl_files"] == 11 and st["wsdl_services"] == 8 and st["wsdl_operations"] == 29
    assert st["xsd_files"] == 11 and st["svc_endpoints"] == 5
    assert [e["file"].rsplit("/", 1)[-1] for e in errors] == ["brokenWsdl.wsdl"]          # the corpus names it so: a truncated file
    assert {u["kind"] for u in unres} == {"service_implementation"} and len(unres) == 5
    assert all(n["label"] in ("Service", "ServiceOperation", "XmlSchema") for n in nodes)
