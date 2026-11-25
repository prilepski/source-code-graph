"""The fixture for the cross-solution LLM linker (Phase 9, stage 1): the real baseline repository `shop` (tests/baseline_repo.py, untouched) plus a
second repository `legacy` with two more places: the solution `Legacy` (a SQL project `Crm` and a VB6 project `Acme`) and a classic ASP site that is
in no solution. The graph is built by the real adapters (project-build, tsql, xml, vb6-asp) and the real link stage, so every unresolved reference is
one the pipeline really leaves behind.

SYNTHETIC. The names in `legacy` were invented to give the candidate rules something to find (a renamed table, a plural, a typo, a prefix, a same-named
class of another library) and something to refuse (a name nothing matches, a generic name without corroboration, a look-alike that is a different
thing). The labels in tests/llm-eval/labels.jsonl were made by an AI assistant (Claude), not by a human. Running the tooling on this fixture
demonstrates the tooling; it is not evidence of how any model would do.

The truth table `LABELS` is the single source of the committed labels file (a test keeps them equal).
"""
from __future__ import annotations

import json
from pathlib import Path

import baseline_repo

MSB = 'xmlns="http://schemas.microsoft.com/developer/msbuild/2003"'

# defined by the legacy SQL project `Crm` (database crm): table or procedure name -> file
CRM_TABLES = ["Orders_Archive", "Foreign1", "Thing", "Invoice_Archive", "CustomerNotes", "PriceRules", "ShipmentLog", "Warehouse_Stock",
              "InventoryAudit", "SupplierContacts", "ProductCategories", "TaxRates"]
CRM_PROCS = ["GetUsers", "usp_RecalcQuote", "usp_ArchiveInvoices"]

SLN = """Microsoft Visual Studio Solution File, Format Version 12.00
Project("{00D1A9C2-B5F0-4AF3-8072-F6C62B433612}") = "Crm", "db\\Crm.sqlproj", "{AAAAAAAA-1111-1111-1111-111111111111}"
EndProject
Project("{F184B08F-C81C-45F6-A57F-5ABD9991F28F}") = "Acme", "vb\\Acme.vbp", "{BBBBBBBB-2222-2222-2222-222222222222}"
EndProject
"""

SQLPROJ = (f'<Project DefaultTargets="Build" {MSB}>\n  <PropertyGroup><Name>Crm</Name></PropertyGroup>\n  <ItemGroup>\n'
           + "".join(f'    <Build Include="Tables\\{t}.sql" />\n' for t in CRM_TABLES)
           + "".join(f'    <Build Include="Procs\\{p}.sql" />\n' for p in CRM_PROCS) + "  </ItemGroup>\n</Project>\n")

VBP = ('Type=OleDll\nClass=Quote; Quote.cls\nClass=PriceList; PriceList.cls\nName="Acme"\nExeName32="Acme.dll"\nCompatibleMode="1"\n')
CLS = """VERSION 1.0 CLASS
BEGIN
  MultiUse = -1  'True
END
Attribute VB_Name = "{name}"
Attribute VB_Creatable = True
Attribute VB_Exposed = True
Public Sub Run()
End Sub
"""

# (reference text as written in the ASP site, the truth: a node id or "none", unresolved kind, what makes it interesting)
SQL_REFERENCES = [
    ("dbo.InvoiceArchive", "sqltable:crm.dbo.invoice_archive", "separators differ"),
    ("dbo.Customer_Notes", "sqltable:crm.dbo.customernotes", "separators differ"),
    ("dbo.PriceRule", "sqltable:crm.dbo.pricerules", "singular for plural"),
    ("dbo.ShipmentsLog", "sqltable:crm.dbo.shipmentlog", "plural in the wrong place"),
    ("dbo.WarehouseStock", "sqltable:crm.dbo.warehouse_stock", "separators differ"),
    ("dbo.InventoryAudits", "sqltable:crm.dbo.inventoryaudit", "plural for singular"),
    ("dbo.SupplierContact", "sqltable:crm.dbo.suppliercontacts", "singular for plural"),
    ("dbo.ProductCategory", "sqltable:crm.dbo.productcategories", "singular for plural"),
    ("dbo.TaxRate", "sqltable:crm.dbo.taxrates", "singular for plural"),
    ("dbo.PriceRuleHistory", "none", "a different table: nothing in the candidate list"),
    ("dbo.Warehouse", "none", "a prefix of another name, not that table"),
]
SQL_EXEC_REFERENCES = [
    ("dbo.RecalcQuote", "sqlproc:crm.dbo.usp_recalcquote", "type prefix usp_ missing"),
    ("dbo.ArchiveInvoices", "sqlproc:crm.dbo.usp_archiveinvoices", "type prefix usp_ missing"),
    ("dbo.GetUser", "sqlproc:crm.dbo.getusers", "generic name, no corroboration: not proposed (a candidate recall miss on purpose)"),
    ("Crm.dbo.GetUser", "sqlproc:crm.dbo.getusers", "generic name, corroborated by the shared database crm"),
]

ASP_HEAD = """<%@ Language=VBScript %>
<!-- #include file="inc/db_conn.asp" -->
<!-- #include file="inc/dbconn.asp" -->
<%
Option Explicit
Dim conn, rs, q, pl, other, up, lateObj, mixed, prog, kind
Set conn = Server.CreateObject("ADODB.Connection")
Set q = Server.CreateObject("Acme.Quotes")
Set pl = Server.CreateObject("AcmePricing.PriceList")
Set other = Server.CreateObject("Contoso.Quote")
Set up = Server.CreateObject("Persits.Upload")
prog = Request("prog")
kind = Request("kind")
Set lateObj = CreateObject(prog)
Set mixed = CreateObject("Acme." & kind)
"""


def _asp_page() -> str:
    lines = [ASP_HEAD.rstrip("\n")]
    for text, _truth, _why in SQL_REFERENCES:
        lines.append(f'Set rs = conn.Execute("SELECT * FROM {text}")')
    for text, _truth, _why in SQL_EXEC_REFERENCES:
        lines.append(f'conn.Execute "EXEC {text} 1"')
    lines.append("%>\n<html><body>reports</body></html>")
    return "\n".join(lines) + "\n"


LEGACY_FILES: dict[str, str] = {
    "Legacy.sln": SLN,
    "db/Crm.sqlproj": SQLPROJ,
    **{f"db/Tables/{t}.sql": f"CREATE TABLE [dbo].[{t}] (\n  [Id] INT NOT NULL PRIMARY KEY,\n  [Name] NVARCHAR(50) NULL\n);\n" for t in CRM_TABLES},
    **{f"db/Procs/{p}.sql": f"CREATE PROCEDURE dbo.{p} @Id INT AS SELECT @Id;\n" for p in CRM_PROCS},
    "vb/Acme.vbp": VBP,
    "vb/Quote.cls": CLS.format(name="Quote"),
    "vb/PriceList.cls": CLS.format(name="PriceList"),
    "web/reports.asp": _asp_page(),
    "web/inc/db_conn.asp": "<%\nDim cn\n%>\n",
}


def _label(frm: str, kind: str, text: str, truth: str, note: str) -> dict:
    return {"from": frm, "kind": kind, "text": text, "true": truth, "labeller": "claude-assistant", "labeller_type": "ai", "date": "2026-11-25",
            "note": note}


PAGE = "asp:legacy/web/reports.asp"
STMT = "ibatis:Orders.ArchiveOrder"
PROC = "sqlproc:shop.dbo.usp_saveorder"
ADHOC = "file:shop/scripts/adhoc.sql"
LABELS: list[dict] = [
    # references of the real baseline repository (the truth is what the AI labeller judged from the names; no human has reviewed it)
    _label(STMT, "sql_object_not_found", "dbo.OrdersArchive", "sqltable:crm.dbo.orders_archive", "baseline reference; the archive table was renamed"),
    _label(PROC, "cross_database_not_in_repository", "UnknownDb.dbo.Foreign1", "sqltable:crm.dbo.foreign1", "baseline reference; same name, database unknown"),
    _label(PROC, "linked_server", "LinkedSrv.RemoteDb.dbo.Things", "none", "baseline reference; a linked server's table, not crm.dbo.Thing (a trap)"),
    _label(PROC, "sql_object_not_found", "dbo.usp_Missing", "none", "baseline reference; no such procedure anywhere"),
    _label(ADHOC, "sql_object_not_found", "dbo.Nothing", "none", "baseline reference; nothing like it"),
    # synthetic references (invented code in tests/llm_repo.py)
    *[_label(PAGE, "sql_object_not_found", t, tr, "synthetic; " + why) for t, tr, why in SQL_REFERENCES],
    *[_label(PAGE, "sql_object_not_found", t, tr, "synthetic; " + why) for t, tr, why in SQL_EXEC_REFERENCES],
    _label(PAGE, "progid_not_found", "Acme.Quotes", "vb6:legacy/vb/Acme.vbp:Quote", "synthetic; plural for singular"),
    _label(PAGE, "progid_not_found", "AcmePricing.PriceList", "vb6:legacy/vb/Acme.vbp:PriceList", "synthetic; the library was renamed"),
    _label(PAGE, "progid_not_found", "Contoso.Quote", "none", "synthetic; same class name, another vendor's component (a trap)"),
    _label(PAGE, "progid_not_found", "Persits.Upload", "none", "synthetic; a third-party component"),
    _label(PAGE, "late_bound_createobject", "prog", "none", "synthetic; a variable, nothing to match"),
    _label(PAGE, "late_bound_createobject", '"Acme." & kind', "none", "synthetic; the class is chosen at run time: ambiguous between the two Acme classes"),
    _label(PAGE, "missing_include", "inc/dbconn.asp", "aspinc:legacy/web/inc/db_conn.asp", "synthetic; includes the file under another spelling"),
]


def write_repos(root: Path) -> dict[str, Path]:
    """Write both repositories under `root` (as bytes: the same on every platform) and return their paths."""
    shop = baseline_repo.write_repo(root / "src" / "shop")
    legacy = root / "src" / "legacy"
    for rel, text in LEGACY_FILES.items():
        p = legacy / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))
    return {"shop": shop, "legacy": legacy}


def config_dict(root: Path, repos: dict[str, Path], llm: dict | None = None, snippets: bool = True) -> dict:
    cfg = {"version": 1, "output": {"dir": str(root / "out"), "include_snippets": snippets},
           "repositories": [{"name": n, "path": str(p)} for n, p in repos.items()],
           "adapters": [{"builtin": "project-build"}, {"builtin": "tsql"}, {"builtin": "xml"}, {"builtin": "vb6-asp"}]}
    if llm is not None:
        cfg["llm"] = llm
    return cfg


def write_config(root: Path, repos: dict[str, Path], llm: dict | None = None, snippets: bool = True, name: str = "config.json") -> Path:
    p = root / name
    p.write_text(json.dumps(config_dict(root, repos, llm, snippets)), encoding="utf-8")
    return p


def labels_jsonl() -> str:
    return "".join(json.dumps(l, sort_keys=True, ensure_ascii=False) + "\n" for l in LABELS)
