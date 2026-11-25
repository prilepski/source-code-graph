"""End to end with the real codegraph: C# caller -> iBATIS statement -> stored procedure / table, and an ASMX endpoint -> its class.
Skipped when codegraph is not installed."""
from __future__ import annotations

import json

import pytest

from legacy_graph import config, loader, orchestrator

pytestmark = pytest.mark.codegraph
MSB = 'xmlns="http://schemas.microsoft.com/developer/msbuild/2003"'

FILES = {
    "src/Shop/Shop.csproj": f'<Project {MSB}><PropertyGroup><AssemblyName>Acme.Shop</AssemblyName></PropertyGroup><ItemGroup>'
                            '<Compile Include="AccountRepository.cs" /><Compile Include="Account.cs" /><Compile Include="AccountService.cs" /></ItemGroup></Project>',
    "src/Shop/Account.cs": "namespace Acme.Shop\n{\n    public class Account { public int Id; }\n}\n",
    "src/Shop/AccountRepository.cs": "using IBatisNet.DataMapper;\nnamespace Acme.Shop\n{\n    public class AccountRepository\n    {\n"
                                     "        ISqlMapper mapper;\n        public Account Get(int id)\n        {\n"
                                     "            return (Account) mapper.QueryForObject(\"Account.GetAccount\", id);\n        }\n"
                                     "        public void Purge()\n        {\n            mapper.Update(\"Account.Purge\", null);\n        }\n"
                                     "        public void Missing()\n        {\n            mapper.Update(\"Account.NoSuchStatement\", null);\n        }\n    }\n}\n",
    "src/Shop/AccountService.cs": "namespace Acme.Shop\n{\n    public class AccountService\n    {\n        [WebMethod]\n"
                                  "        public int Count() { return 1; }\n    }\n}\n",
    "src/Shop/Account.asmx": '<%@ WebService Class="Acme.Shop.AccountService, Acme.Shop" %>\n',
    "src/Shop/SqlMap.config": '<sqlMapConfig><alias><typeAlias alias="Account" type="Acme.Shop.Account, Acme.Shop"/></alias>'
                              '<sqlMaps><sqlMap resource="Maps/Account.xml"/></sqlMaps></sqlMapConfig>',
    "src/Shop/Maps/Account.xml": '<sqlMap namespace="Account">\n'
                                 '  <select id="GetAccount" parameterClass="int" resultClass="Account">SELECT Id, Name FROM dbo.Accounts WHERE Id = #id#</select>\n'
                                 '  <procedure id="Purge">dbo.ps_PurgeAccounts</procedure>\n'
                                 '  <select id="Ghost">SELECT * FROM dbo.NoSuchTable</select>\n</sqlMap>\n',
    "db/schema.sql": "CREATE TABLE dbo.Accounts (Id int PRIMARY KEY, Name nvarchar(50));\nGO\n"
                     "CREATE PROCEDURE dbo.ps_PurgeAccounts AS DELETE FROM dbo.Accounts;\nGO\n",
}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("ibe2e")
    repo = tmp / "src" / "shop"
    for rel, text in FILES.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))
    cfgp = tmp / "config.json"
    cfgp.write_text(json.dumps({"version": 1, "output": {"dir": str(tmp / "out"), "keep_intermediate": True},
                                "repositories": [{"name": "shop", "path": str(repo)}],
                                "adapters": [{"builtin": "project-build"}, {"builtin": "tsql"}, {"builtin": "xml"}, {"builtin": "codegraph"}]}),
                    encoding="utf-8")
    return orchestrator.run_build(config.load_config(cfgp))


def q(res, sql, *a):
    con = loader.open_readonly(res.layout.db)
    try:
        return con.execute(sql, a).fetchall()
    finally:
        con.close()


def edges(res, rel):
    return set(q(res, "SELECT src_key, dst_key FROM v_edges_named WHERE rel=?", rel))


def test_nothing_is_rejected(built):
    assert built.assembled.rejections == [], [r.reason for r in built.assembled.rejections]


def test_the_chain_caller_to_statement_to_procedure_and_table(built):
    get = "dotnet:acme.shop:Acme.Shop.AccountRepository.Get(int)"
    purge = "dotnet:acme.shop:Acme.Shop.AccountRepository.Purge()"
    calls = edges(built, "CALLS")
    assert (get, "ibatis:Account.GetAccount") in calls and (purge, "ibatis:Account.Purge") in calls
    assert ("ibatis:Account.GetAccount", "sqltable:_.dbo.accounts") in edges(built, "READS") or \
           any(d.endswith("dbo.accounts") for s, d in edges(built, "READS") if s == "ibatis:Account.GetAccount")
    execs = {(s, d) for s, d in edges(built, "EXECUTES") if s == "ibatis:Account.Purge"}
    assert len(execs) == 1 and next(iter(execs))[1].endswith("dbo.ps_purgeaccounts")
    maps = {(s, d) for s, d in edges(built, "MAPS_TO") if s.startswith("ibatis:")}
    assert any(s == "ibatis:Account.Purge" and d.endswith("ps_purgeaccounts") for s, d in maps)


def test_the_statement_uses_its_entity_type_through_the_alias(built):
    assert ("ibatis:Account.GetAccount", "dotnet:acme.shop:Acme.Shop.Account") in edges(built, "USES_TYPE")


def test_references_that_cannot_be_resolved_are_listed_with_a_reason_not_guessed(built):
    kinds = {(r[0], r[1]) for r in q(built, "SELECT kind, ref_text FROM unresolved")}
    assert ("ibatis_statement_not_found", "Account.NoSuchStatement") in kinds
    assert ("sql_object_not_found", "dbo.NoSuchTable") in kinds


def test_the_asmx_endpoint_is_linked_to_its_class_and_operation(built):
    svc = "service:shop/src/Shop/Account.asmx"
    assert ("dotnet:acme.shop:Acme.Shop.AccountService", svc) in edges(built, "EXPOSES")
    assert (svc, "svc:Acme.Shop.AccountService:Count") in edges(built, "EXPOSES")
    assert ("dotnet:acme.shop:Acme.Shop.AccountService.Count()", "svc:Acme.Shop.AccountService:Count") in edges(built, "EXPOSES")
