"""The xml adapter on a small repository: iBATIS maps and configuration, application configuration, XSD, XSLT, WSDL, ASMX."""
from __future__ import annotations

import json

import pytest

from legacy_graph.adapters.xmlfiles import adapter, redact, sqltext
from legacy_graph.adapters.msbuild import parse_xml

FILES = {
    "SqlMap.config": '''<?xml version="1.0" encoding="utf-8"?>
<sqlMapConfig xmlns="http://ibatis.apache.org/dataMapper">
  <alias><typeAlias alias="Account" type="Acme.Domain.Account, Acme.Domain"/></alias>
  <database><dataSource name="x" connectionString="Data Source=srv;Initial Catalog=Shop;User ID=sa;Password=hunter2;"/></database>
  <sqlMaps><sqlMap resource="Maps/Account.xml"/><sqlMap resource="Maps\\Missing.xml"/></sqlMaps>
</sqlMapConfig>''',
    "Maps/Account.xml": '''<?xml version="1.0" encoding="utf-8" ?>
<sqlMap namespace="Account" xmlns="http://ibatis.apache.org/mapping">
  <sql id="cols">a.Id, a.Name</sql>
  <select id="GetAccount" parameterClass="int" resultClass="Account">
    SELECT <include refid="cols"/> FROM dbo.Account a
    <dynamic prepend="WHERE"><isNotNull property="id">a.Id = #id#</isNotNull></dynamic>
  </select>
  <insert id="AddAccount" parameterClass="Account">
    INSERT INTO Account (Name) VALUES (#Name#)
  </insert>
  <procedure id="Purge" parameterClass="Account">dbo.[ps_Purge]</procedure>
  <select id="Dyn">SELECT * FROM $table$ t JOIN Other o ON o.Id = t.Id</select>
</sqlMap>''',
    "web.config": '''<configuration>
<connectionStrings><add name="Main" connectionString="Server=s1;Database=Shop;User Id=u;Password=p4ss" providerName="System.Data.SqlClient"/></connectionStrings>
<appSettings><add key="Mode" value="prod"/><add key="ApiKey" value="abc"/><add key="Misc" value="a;b=c;Password=z"/></appSettings></configuration>''',
    "Svc/Account.asmx": '<%@ WebService Language="C#" Class="Acme.Svc.AccountService, Acme.Svc" %>\n',
    "Svc/Orders.svc": '<%@ ServiceHost Service="Acme.Svc.OrderService" Factory="x" %>\n',
    "Svc/Broken.asmx": "no directive here",
    "Schemas/Order.xsd": '''<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" targetNamespace="urn:acme:order">
  <xs:include schemaLocation="Common.xsd"/><xs:import namespace="x" schemaLocation="http://example.org/x.xsd"/><xs:include schemaLocation="Nope.xsd"/>
  <xs:element name="Order" type="OrderType"/><xs:complexType name="OrderType"/></xs:schema>''',
    "Schemas/Common.xsd": '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:simpleType name="Id"/></xs:schema>',
    "Xslt/t.xsl": '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"><xsl:import href="../Xslt/base.xsl"/><xsl:template match="/"/></xsl:stylesheet>',
    "Xslt/base.xsl": '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform"/>',
    "Wsdl/a.wsdl": '''<definitions xmlns="http://schemas.xmlsoap.org/wsdl/" targetNamespace="urn:acme:calc" name="Calc">
  <portType name="CalcSoap"><operation name="Add"/><operation name="Sub"/></portType>
  <portType name="Unused"><operation name="Z"/></portType>
  <binding name="CalcBinding" type="tns:CalcSoap"/>
  <service name="CalcService"><port name="p" binding="tns:CalcBinding"><address location="http://h/calc"/></port></service></definitions>''',
    "bad.xml": "<a><b></a>",
    "doctype.xml": '<!DOCTYPE x [<!ENTITY e "boom">]><x>&e;</x>',
    "other.xml": "<settings/>",
}


@pytest.fixture(scope="module")
def out(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("xmlad")
    repo = tmp / "repo"
    for rel, text in FILES.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))
    o = tmp / "out"
    stats = adapter.run("r", repo, o)
    rd = lambda n: [json.loads(x) for x in (o / n).read_text(encoding="utf-8").splitlines()]
    return {"stats": stats, "nodes": {n["id"]: n for n in rd("nodes.jsonl")}, "edges": rd("edges.jsonl"), "unres": rd("unresolved.jsonl"),
            "errors": rd("errors.jsonl"), "dir": o}


def edges(out, rel):
    return {(e["from"], e["to"]) for e in out["edges"] if e["rel"] == rel}


def unres(out, kind, frm=None):
    return sorted((u["from"], u["text"]) for u in out["unres"] if u["kind"] == kind and (frm is None or u["from"] == frm))


def test_statements_from_a_map_with_namespace_kind_and_database_hint_from_the_configuration(out):
    s = out["nodes"]["ibatis:Account.GetAccount"]
    assert s["label"] == "IbatisStatement" and s["props"]["kind"] == "select" and s["props"]["namespace"] == "Account"
    assert s["props"]["database"] == "Shop" and s["file"] == "r/Maps/Account.xml" and s["line"] == 4
    assert out["nodes"]["ibatis:Account.Purge"]["props"]["kind"] == "procedure"


def test_sql_names_come_out_of_flattened_dynamic_tags_and_includes(out):
    assert unres(out, "sql_read", "ibatis:Account.GetAccount") == [("ibatis:Account.GetAccount", "dbo.Account")]
    assert unres(out, "sql_write", "ibatis:Account.AddAccount") == [("ibatis:Account.AddAccount", "Account")]


def test_a_procedure_element_names_the_procedure_as_declared(out):
    rec = [u for u in out["unres"] if u["kind"] == "sql_exec"]
    assert [(u["from"], u["text"], u.get("declared")) for u in rec] == [("ibatis:Account.Purge", "dbo.ps_purge", True)]


def test_a_name_built_from_a_placeholder_is_never_reported(out):
    reads = [u["text"] for u in out["unres"] if u["from"] == "ibatis:Account.Dyn" and u["kind"] == "sql_read"]
    assert reads == ["Other"] and out["stats"]["dynamic_names_skipped"] == 1


def test_type_references_expand_aliases_and_skip_builtins(out):
    got = unres(out, "ibatis_type_ref")
    assert ("ibatis:Account.GetAccount", "Acme.Domain.Account") in got and ("ibatis:Account.AddAccount", "Acme.Domain.Account") in got
    assert all(t != "int" for _, t in got)


def test_configuration_imports_the_maps_it_lists_and_reports_the_missing_one(out):
    assert ("file:r/SqlMap.config", "file:r/Maps/Account.xml") in edges(out, "IMPORTS")
    assert unres(out, "ibatis_map_not_found") == [("file:r/SqlMap.config", "Maps\\Missing.xml")]


def test_no_secret_reaches_any_output_file(out):
    blob = "".join(p.read_text(encoding="utf-8") for p in out["dir"].iterdir())
    for secret in ("hunter2", "p4ss", "Password", "a;b=c"):
        assert secret not in blob


def test_connection_strings_keep_only_server_database_provider(out):
    n = out["nodes"]["config:r/web.config#connectionStrings/Main"]["props"]
    assert n == {"name": "Main", "section": "connectionStrings", "provider": "System.Data.SqlClient", "server": "s1", "database": "Shop"}


def test_app_settings_values_are_redacted_when_secret_like(out):
    v = {k.split("/")[-1]: n["props"]["value"] for k, n in out["nodes"].items() if "#appSettings/" in k}
    assert v == {"Mode": "prod", "ApiKey": "[redacted]", "Misc": "[redacted]"}


def test_asmx_and_svc_become_services_with_an_implementation_to_link(out):
    assert out["nodes"]["service:r/Svc/Account.asmx"]["props"] == {"name": "Account.asmx", "kind": "asmx", "implementation": "Acme.Svc.AccountService"}
    assert out["nodes"]["service:r/Svc/Orders.svc"]["props"]["kind"] == "svc"
    assert unres(out, "service_implementation") == [("service:r/Svc/Account.asmx", "Acme.Svc.AccountService"),
                                                    ("service:r/Svc/Orders.svc", "Acme.Svc.OrderService")]
    assert any(e["file"] == "r/Svc/Broken.asmx" for e in out["errors"])


def test_xsd_nodes_and_relative_imports(out):
    n = out["nodes"]["xsd:r/Schemas/Order.xsd"]["props"]
    assert n["target_namespace"] == "urn:acme:order" and n["elements"] == ["Order"] and n["types"] == 1
    assert ("file:r/Schemas/Order.xsd", "xsd:r/Schemas/Common.xsd") in edges(out, "IMPORTS")
    assert unres(out, "schema_not_found") == [("file:r/Schemas/Order.xsd", "Nope.xsd")] and out["stats"]["schema_refs_external"] == 1


def test_xslt_and_its_import(out):
    assert out["nodes"]["xslt:r/Xslt/t.xsl"]["props"]["templates"] == 1
    assert ("file:r/Xslt/t.xsl", "file:r/Xslt/base.xsl") in edges(out, "IMPORTS")


def test_wsdl_services_operations_and_exposure_through_the_bound_port_type(out):
    assert {"svc:CalcSoap:Add", "svc:CalcSoap:Sub", "svc:Unused:Z", "service:urn:acme:calc#CalcService"} <= set(out["nodes"])
    exp = edges(out, "EXPOSES")
    assert ("service:urn:acme:calc#CalcService", "svc:CalcSoap:Add") in exp and ("service:urn:acme:calc#CalcService", "svc:Unused:Z") not in exp
    assert out["nodes"]["service:urn:acme:calc#CalcService"]["props"]["endpoints"] == ["http://h/calc"]


def test_files_that_do_not_parse_are_errors_not_guesses(out):
    bad = {e["file"]: e["message"] for e in out["errors"]}
    assert "r/bad.xml" in bad and "entity declarations" in bad["r/doctype.xml"] and out["stats"]["unparsed_files"] == 2
    assert out["stats"]["other_xml_files"] == 1


def test_the_output_is_deterministic(tmp_path):
    repo = tmp_path / "r"
    for rel, text in FILES.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes(text.encode("utf-8"))
    adapter.run("r", repo, tmp_path / "a")
    adapter.run("r", repo, tmp_path / "b")
    for name in ("nodes.jsonl", "edges.jsonl", "unresolved.jsonl", "errors.jsonl"):
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()


def test_a_provider_variant_map_with_the_same_ids_is_one_node_with_the_union_of_names(tmp_path):
    repo = tmp_path / "r"
    (repo / "Maps/Oracle").mkdir(parents=True)
    (repo / "Maps/Sql").mkdir(parents=True)
    body = '<sqlMap namespace="A"><select id="Get">SELECT * FROM {}</select></sqlMap>'
    (repo / "Maps/Oracle/A.xml").write_text(body.format("dbo.T_ORA"), encoding="utf-8")
    (repo / "Maps/Sql/A.xml").write_text(body.format("dbo.T_SQL"), encoding="utf-8")
    st = adapter.run("r", repo, tmp_path / "o")
    recs = [json.loads(x) for x in (tmp_path / "o/unresolved.jsonl").read_text(encoding="utf-8").splitlines()]
    assert st["statements"] == 1 and st["statement_redefinitions"] == 1
    assert sorted(r["text"] for r in recs) == ["dbo.T_ORA", "dbo.T_SQL"]


def test_mybatis_mapper_and_configuration(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / "mapper.xml").write_text('<mapper namespace="x.UserMapper"><select id="find" resultType="User" parameterType="int">'
                                     'SELECT * FROM users WHERE id = #{id} AND n = ${name}</select></mapper>', encoding="utf-8")
    (repo / "mybatis.xml").write_text('<configuration><typeAliases><typeAlias alias="User" type="com.acme.User"/></typeAliases>'
                                      '<mappers><mapper resource="mapper.xml"/></mappers></configuration>', encoding="utf-8")
    adapter.run("r", repo, tmp_path / "o")
    recs = [json.loads(x) for x in (tmp_path / "o/unresolved.jsonl").read_text(encoding="utf-8").splitlines()]
    assert ("ibatis_type_ref", "com.acme.User") in {(r["kind"], r["text"]) for r in recs}
    assert ("sql_read", "users") in {(r["kind"], r["text"]) for r in recs}


def test_vendor_files_are_not_read(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / "m.xml").write_text('<sqlMap namespace="A"><select id="Get">SELECT 1 FROM t</select></sqlMap>', encoding="utf-8")
    ff = tmp_path / "nodes.jsonl"
    ff.write_text(json.dumps({"label": "File", "props": {"path": "m.xml"}, "origin": "vendor"}) + "\n", encoding="utf-8")
    assert adapter.run("r", repo, tmp_path / "o", ff)["files_read"] == 0


# ---- the pieces
def test_redaction_rules():
    assert redact.setting_value("Mode", "prod") == "prod"
    assert redact.setting_value("DbPassword", "x") == "[redacted]"
    assert redact.setting_value("Anything", "https://u:p@host/") == "[redacted]"
    assert redact.setting_value("Anything", "Server=s;Database=d;") == "[redacted]"
    assert redact.setting_value("Long", "x" * 500).endswith("...")
    assert redact.connection_facts("Data Source=a;Initial Catalog=b;Integrated Security=SSPI;Pwd=zz") == {
        "server": "a", "database": "b", "integrated_security": "true"}


def test_parameter_markers_become_t_sql_and_placeholders_become_unresolvable():
    assert sqltext.neutralise("a=#id# AND b=#x:VARCHAR# AND c=${t} AND d=$u$ AND e=#{p,jdbcType=INT}") == "a=@id AND b=@x AND c=__dyn__ AND d=__dyn__ AND e=@p"


def test_include_cycles_and_unknown_refids_do_not_hang():
    root = parse_xml(b'<sqlMap><sql id="a">x <include refid="a"/></sql><select id="s"><include refid="a"/> <include refid="zzz"/> FROM t</select></sqlMap>')
    frags = {c.attrs["id"]: c for c in root.children if c.tag == "sql"}
    assert "FROM t" in sqltext.flatten(root.children[1], frags)


def test_ibatis_net_wrappers_variables_and_parent_relative_resources(tmp_path):
    repo = tmp_path / "r"
    (repo / "test/Maps/MSSQL").mkdir(parents=True)
    (repo / "test/Maps/MSSQL/A.xml").write_text('<sqlMap namespace="A"><resultMaps><resultMap id="rm" class="Acme.Dom.A"/></resultMaps>'
                                                 '<statements><sql id="c">Id</sql><select id="Get" resultMap="rm">SELECT <include refid="c"/> FROM dbo.T</select>'
                                                 '</statements></sqlMap>', encoding="utf-8")
    (repo / "test/cfg.config").write_text('<sqlMapConfig><sqlMaps><sqlMap resource="../../../Maps/MSSQL/A.xml"/><sqlMap resource="../../../${dir}/MSSQL/B.xml"/></sqlMaps></sqlMapConfig>',
                                          encoding="utf-8")
    adapter.run("r", repo, tmp_path / "o")
    nodes = [json.loads(x) for x in (tmp_path / "o/nodes.jsonl").read_text(encoding="utf-8").splitlines()]
    recs = [json.loads(x) for x in (tmp_path / "o/unresolved.jsonl").read_text(encoding="utf-8").splitlines()]
    edges_ = [json.loads(x) for x in (tmp_path / "o/edges.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [n["id"] for n in nodes] == ["ibatis:A.Get"]
    assert {(r["kind"], r["text"]) for r in recs} == {("ibatis_type_ref", "Acme.Dom.A"), ("sql_read", "dbo.T"), ("unexpanded_variable", "../../../${dir}/MSSQL/B.xml")}
    assert ("IMPORTS", "file:r/test/cfg.config", "file:r/test/Maps/MSSQL/A.xml") in {(e["rel"], e["from"], e["to"]) for e in edges_}


def test_sql_server_catalog_names_are_not_reported():
    names, _ = sqltext.scan_names("m.xml", "SELECT * FROM dbo.sysobjects o JOIN sys.tables t ON 1=1 JOIN dbo.Real r ON 1=1")
    assert [n for _, n, _ in names] == ["dbo.Real"]


def test_a_connection_string_with_variables_gets_its_database_from_the_properties_file(tmp_path):
    repo = tmp_path / "r"
    (repo / "Maps").mkdir(parents=True)
    (repo / "database.config").write_text('<settings><add key="database" value="IBatisNet"/><add key="password" value="topsecret"/></settings>', encoding="utf-8")
    (repo / "SqlMap.config").write_text('<sqlMapConfig><properties resource="database.config"/><database><dataSource name="n" '
                                        'connectionString="Data Source=x;Database=${database};Password=${password}"/></database>'
                                        '<sqlMaps><sqlMap resource="Maps/A.xml"/></sqlMaps></sqlMapConfig>', encoding="utf-8")
    (repo / "Maps/A.xml").write_text('<sqlMap namespace="A"><select id="G">SELECT 1 FROM dbo.T</select></sqlMap>', encoding="utf-8")
    adapter.run("r", repo, tmp_path / "o")
    out = {n["id"]: n for n in map(json.loads, (tmp_path / "o/nodes.jsonl").read_text(encoding="utf-8").splitlines())}
    assert out["ibatis:A.G"]["props"]["database"] == "IBatisNet"
    assert "topsecret" not in "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "o").iterdir())
