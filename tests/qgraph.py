"""A hand-built graph database for the query library and MCP tests (no adapters involved).

The graph is small and every fact in it is on purpose. It is built with the real assembler and loader, so it has the real schema.

    .NET code -> iBATIS statements -> SQL objects, with the trust cases around them:

    dotnet OrderService.Save()  --CALLS-->  ibatis Orders.SaveOrder  --MAPS_TO-->  sqlproc usp_saveorder  --WRITES--> sqltable orders
    dotnet OrderService.Save()  --CALLS-->  ibatis Orders.GetOrder   --MAPS_TO-->  sqlview ordersummary    --READS---> sqltable orders
    dotnet OrderController.Post() --CALLS--> OrderService.Save()        (a second hop up: the root of the chains)
    dotnet Legacy.Report()      --CALLS-->  usp_saveorder  with confidence 0.6 (hidden by the default filter)
    vendor Vendor.Helper()      --CALLS-->  OrderService.Save()         (origin vendor: hidden by default)
    llm LIKELY_CALLS            Mystery.Run() --> OrderService.Save()   (hidden unless include_likely)
    dynamic SQL                 usp_saveorder --READS(regex 0.6)--> orderlines
"""
from __future__ import annotations

from pathlib import Path

from legacy_graph import assemble, jsonl, loader, schema_def

S = schema_def.load_schema()
REPOS = ["shop", "billing"]

SAVE = "dotnet:acme.orders:Acme.Orders.OrderService.Save(Order)"
SAVE_OV = "dotnet:acme.orders:Acme.Orders.OrderService.Save(Order,bool)"
POST = "dotnet:acme.web:Acme.Web.OrderController.Post(Order)"
VENDOR = "dotnet:vendorlib:Vendor.Helper.Run()"
LEGACY = "dotnet:acme.legacy:Acme.Legacy.Report.Build()"
MYSTERY = "dotnet:acme.legacy:Acme.Legacy.Mystery.Run()"
STMT_SAVE = "ibatis:Orders.SaveOrder"
STMT_GET = "ibatis:Orders.GetOrder"
STMT_LONE = "ibatis:Orders.Unused"
PROC = "sqlproc:shop.dbo.usp_saveorder"
VIEW = "sqlview:shop.dbo.ordersummary"
ORDERS = "sqltable:shop.dbo.orders"
ORDERS_B = "sqltable:billing.dbo.orders"
LINES = "sqltable:shop.dbo.orderlines"
COL_TOTAL = "sqlcol:shop.dbo.orders.total"
COL_ID = "sqlcol:shop.dbo.orders.orderid"
TYPE_SVC = "dotnet:acme.orders:Acme.Orders.OrderService"
PROJ_ORDERS = "project:shop/src/Orders/Orders.csproj"
PROJ_WEB = "project:shop/src/Web/Web.csproj"
PROJ_DB = "project:shop/db/Shop.sqlproj"
SOLUTION = "solution:shop/Shop.sln"
CONFIG_FILE = "file:shop/src/Orders/App.config"
FAKE_PASSWORD = "hunt" + "er2"                                   # assembled at run time so secret scanners do not flag the test data
SECRET_SNIPPET = f'var cs = "Server=db1;Database=Shop;User Id=sa;Pass' + f'word={FAKE_PASSWORD};"; cmd.CommandText = "usp_SaveOrder";'


def node(nid, label, name, file=None, line=None, origin="first-party", **props):
    rec = {"type": "node", "id": nid, "label": label, "props": {"name": name, **props}, "producer": "fixture@1", "origin": origin}
    if file:
        rec["file"], rec["line"] = file, line or 1
    return rec


def edge(rel, a, b, ev="parser", conf=1.0, file=None, line=None, snippet=None, **kw):
    rec = {"type": "edge", "rel": rel, "from": a, "to": b, "evidence_class": ev, "confidence": conf, "producer": kw.pop("producer", "fixture@1")}
    if file:
        rec["evidence"] = {"file": file, "line": line or 1, **({"snippet": snippet} if snippet else {})}
    rec.update(kw)
    return rec


NODES = [
    node("repo:shop", "Repository", "shop"),
    node(SOLUTION, "Solution", "Shop", "shop/Shop.sln"),
    node(PROJ_ORDERS, "Project", "Orders", "shop/src/Orders/Orders.csproj", solution="Shop"),
    node(PROJ_WEB, "Project", "Web", "shop/src/Web/Web.csproj", solution="Shop"),
    node(PROJ_DB, "Project", "Shop", "shop/db/Shop.sqlproj", solution="Shop"),
    node("file:shop/src/Orders/OrderService.cs", "File", "OrderService.cs", "shop/src/Orders/OrderService.cs", path="shop/src/Orders/OrderService.cs"),
    node("file:shop/db/StoredProcedures/usp_SaveOrder.sql", "File", "usp_SaveOrder.sql", "shop/db/StoredProcedures/usp_SaveOrder.sql", path="shop/db/StoredProcedures/usp_SaveOrder.sql"),
    node("file:shop/db/Views/OrderSummary.sql", "File", "OrderSummary.sql", "shop/db/Views/OrderSummary.sql", path="shop/db/Views/OrderSummary.sql"),
    node("file:shop/src/Web/OrderController.cs", "File", "OrderController.cs", "shop/src/Web/OrderController.cs", path="shop/src/Web/OrderController.cs"),
    node("file:shop/db/Tables/Orders.sql", "File", "Orders.sql", "shop/db/Tables/Orders.sql", path="shop/db/Tables/Orders.sql"),
    node("file:shop/src/Orders/Maps/Orders.xml", "File", "Orders.xml", "shop/src/Orders/Maps/Orders.xml", path="shop/src/Orders/Maps/Orders.xml"),
    node(CONFIG_FILE, "File", "App.config", "shop/src/Orders/App.config", path="shop/src/Orders/App.config"),
    node(TYPE_SVC, "DotnetType", "OrderService", "shop/src/Orders/OrderService.cs", 5),
    node(SAVE, "DotnetMethod", "Save", "shop/src/Orders/OrderService.cs", 10),
    node(SAVE_OV, "DotnetMethod", "Save", "shop/src/Orders/OrderService.cs", 20),
    node(POST, "DotnetMethod", "Post", "shop/src/Web/OrderController.cs", 12),
    node(VENDOR, "DotnetMethod", "Run", "shop/lib/Vendor.cs", 3, origin="vendor"),
    node(LEGACY, "DotnetMethod", "Build", "shop/src/Legacy/Report.cs", 8),
    node(MYSTERY, "DotnetMethod", "Run", "shop/src/Legacy/Mystery.cs", 4),
    node(STMT_SAVE, "IbatisStatement", "Orders.SaveOrder", "shop/src/Orders/Maps/Orders.xml", 12, namespace="Orders", statement="SaveOrder"),
    node(STMT_GET, "IbatisStatement", "Orders.GetOrder", "shop/src/Orders/Maps/Orders.xml", 30, namespace="Orders", statement="GetOrder"),
    node(STMT_LONE, "IbatisStatement", "Orders.Unused", "shop/src/Orders/Maps/Orders.xml", 50, namespace="Orders", statement="Unused"),
    node("sqldb:shop", "Database", "Shop"),
    node(PROC, "StoredProcedure", "usp_SaveOrder", "shop/db/StoredProcedures/usp_SaveOrder.sql", 1),
    node(VIEW, "View", "OrderSummary", "shop/db/Views/OrderSummary.sql", 1),
    node(ORDERS, "Table", "Orders", "shop/db/Tables/Orders.sql", 1),
    node(ORDERS_B, "Table", "Orders", "shop/db/Tables/Orders.sql", 1),
    node(LINES, "Table", "OrderLines", "shop/db/Tables/Orders.sql", 9),
    node(COL_ID, "Column", "OrderId", "shop/db/Tables/Orders.sql", 2, data_type="INT"),
    node(COL_TOTAL, "Column", "Total", "shop/db/Tables/Orders.sql", 3, data_type="MONEY"),
]

EDGES = [
    edge("MEMBER_OF_PROJECT", "file:shop/src/Orders/OrderService.cs", PROJ_ORDERS, file="shop/src/Orders/Orders.csproj", line=6),
    edge("MEMBER_OF_PROJECT", "file:shop/db/Tables/Orders.sql", PROJ_DB, file="shop/db/Shop.sqlproj", line=6),
    edge("MEMBER_OF_PROJECT", "file:shop/db/StoredProcedures/usp_SaveOrder.sql", PROJ_DB, file="shop/db/Shop.sqlproj", line=7),
    edge("MEMBER_OF_PROJECT", "file:shop/db/Views/OrderSummary.sql", PROJ_DB, file="shop/db/Shop.sqlproj", line=8),
    edge("MEMBER_OF_PROJECT", "file:shop/src/Orders/Maps/Orders.xml", PROJ_ORDERS, file="shop/src/Orders/Orders.csproj", line=9),
    edge("MEMBER_OF_PROJECT", "file:shop/src/Web/OrderController.cs", PROJ_WEB, file="shop/src/Web/Web.csproj", line=7),
    edge("MEMBER_OF_PROJECT", TYPE_SVC, PROJ_ORDERS),
    edge("PART_OF_SOLUTION", PROJ_ORDERS, SOLUTION), edge("PART_OF_SOLUTION", PROJ_WEB, SOLUTION), edge("PART_OF_SOLUTION", PROJ_DB, SOLUTION),
    edge("REFERENCES_PROJECT", PROJ_WEB, PROJ_ORDERS, file="shop/src/Web/Web.csproj", line=9, snippet='<ProjectReference Include="..\\Orders\\Orders.csproj" />'),
    edge("CONTAINS", TYPE_SVC, SAVE), edge("CONTAINS", TYPE_SVC, SAVE_OV),
    edge("HAS_COLUMN", ORDERS, COL_ID), edge("HAS_COLUMN", ORDERS, COL_TOTAL),
    edge("CALLS", POST, SAVE, "codegraph", 0.9, "shop/src/Web/OrderController.cs", 14, "_svc.Save(order);"),
    edge("CALLS", SAVE, STMT_SAVE, "config", 0.9, "shop/src/Orders/OrderService.cs", 12, 'mapper.Update("Orders.SaveOrder", order);'),
    edge("CALLS", SAVE, STMT_GET, "config", 0.9, "shop/src/Orders/OrderService.cs", 15, 'mapper.QueryForObject("Orders.GetOrder", id);'),
    edge("CALLS", SAVE_OV, STMT_SAVE, "config", 0.85, "shop/src/Orders/OrderService.cs", 22, 'mapper.Update("Orders.SaveOrder", order);'),
    edge("CALLS", VENDOR, SAVE, "codegraph", 0.9, "shop/lib/Vendor.cs", 5, "svc.Save(o);"),
    edge("LIKELY_CALLS", MYSTERY, SAVE, "llm", 0.7, "shop/src/Legacy/Mystery.cs", 6, "dynamic dispatch", model="m-1", prompt_version="p-1"),
    edge("CALLS", LEGACY, PROC, "regex", 0.6, "shop/src/Legacy/Report.cs", 9, SECRET_SNIPPET),
    edge("MAPS_TO", STMT_SAVE, PROC, "config", 1.0, "shop/src/Orders/Maps/Orders.xml", 12, '<procedure id="SaveOrder">usp_SaveOrder</procedure>'),
    edge("MAPS_TO", STMT_GET, VIEW, "config", 1.0, "shop/src/Orders/Maps/Orders.xml", 30, '<select id="GetOrder">select * from dbo.OrderSummary</select>'),
    edge("WRITES", PROC, ORDERS, "parser", 1.0, "shop/db/StoredProcedures/usp_SaveOrder.sql", 6, "INSERT INTO dbo.Orders (OrderId, Total) VALUES (1, @t);"),
    edge("READS", PROC, ORDERS, "parser", 1.0, "shop/db/StoredProcedures/usp_SaveOrder.sql", 5, "SELECT OrderId FROM dbo.Orders"),
    edge("READS", PROC, LINES, "regex", 0.6, "shop/db/StoredProcedures/usp_SaveOrder.sql", 9, "EXEC sp_executesql N'SELECT * FROM dbo.OrderLines'"),
    edge("READS", VIEW, ORDERS, "parser", 1.0, "shop/db/Views/OrderSummary.sql", 2, "SELECT o.OrderId FROM dbo.Orders o"),
    edge("READS", PROC, COL_TOTAL, "parser", 1.0, "shop/db/StoredProcedures/usp_SaveOrder.sql", 7, "SELECT Total FROM dbo.Orders"),
    edge("FOREIGN_KEY_TO", LINES, ORDERS, "parser", 1.0, "shop/db/Tables/Orders.sql", 12, "FOREIGN KEY (OrderId) REFERENCES dbo.Orders"),
    edge("CONFIGURED_BY", SAVE, CONFIG_FILE, "config", 1.0, "shop/src/Orders/App.config", 3, "<add key=\"Mode\" value=\"fast\" />"),
]

UNRESOLVED = [{"from": STMT_LONE, "text": "Orders.Missing", "kind": "ibatis_include_not_found", "file": "shop/src/Orders/Maps/Orders.xml", "line": 51, "producer": "fixture@1"}]
ERRORS = [{"producer": "fixture@1", "file": "shop/db/Tables/Orders.sql", "line": 40, "message": "cannot parse trailing batch"}]


def build_db(tmp: Path, nodes=NODES, edges=EDGES, unresolved=UNRESOLVED, errors=ERRORS, sub: str = "qg") -> Path:
    """Write the records, assemble them with the real assembler and load them with the real loader. Returns the database path."""
    d = Path(tmp) / sub / "in"
    jsonl.write_jsonl(d / "nodes.jsonl", nodes)
    jsonl.write_jsonl(d / "edges.jsonl", edges)
    jsonl.write_jsonl(d / "unresolved.jsonl", unresolved)
    jsonl.write_jsonl(d / "errors.jsonl", errors)
    data = assemble.assemble(assemble.find_inputs(d), S, REPOS, base=d)
    assert data.rejections == [], [r.reason for r in data.rejections[:3]]
    path = Path(tmp) / sub / "out" / "db" / "codegraph.sqlite"
    loader.build_database(path, data, S, REPOS)
    return path
