"""The agent baseline: questions an agent should be able to answer from the graph, with the facts and citations the answer must contain.

Documented in designs/agent-baseline.md. Run by tests/e2e/test_agent_baseline.py and by `python tests/baseline/runner.py`.
Facts come from the fixture repository (tests/baseline_repo.py, tests/tsql_repo.py), which was written so that each answer can be checked by reading
the source. Citations are (file, line) in the repository; `shop/...` is the repository-qualified path the graph stores.

All answers come from the real adapters (project-build, tsql, xml, codegraph) and the link stage.
"""
from __future__ import annotations

from .runner import Q

# ---- node ids
ORDERS, ORDERLINES, CUSTOMERS, INVOICES = "sqltable:shop.dbo.orders", "sqltable:shop.dbo.orderlines", "sqltable:shop.dbo.customers", "sqltable:billing.dbo.invoices"
SAVE_PROC, AUDIT_PROC, VENDOR_PROC = "sqlproc:shop.dbo.usp_saveorder", "sqlproc:shop.dbo.usp_audit", "sqlproc:_.dbo.usp_vendorsync"
SUMMARY_VIEW, FN_LINES, FN_TOTAL, TRG = "sqlview:shop.dbo.ordersummary", "sqlfunc:shop.dbo.fnlines", "sqlfunc:shop.dbo.fnordertotal", "sqltrigger:shop.dbo.trg_orders"
POST = "dotnet:shop.web:Shop.Web.OrderController.Post(Order)"
SHOW = "dotnet:shop.web:Shop.Web.OrderController.Show(int)"
RUN = "dotnet:shop.web:Shop.Web.ReportJob.Run(int)"
PLACE = "dotnet:shop.orders:Shop.Orders.OrderService.Place(Order)"
FIND = "dotnet:shop.orders:Shop.Orders.OrderService.Find(int)"
VALIDATE = "dotnet:shop.orders:Shop.Orders.OrderService.Validate(Order)"
REPO_SAVE = "dotnet:shop.orders:Shop.Orders.OrderRepository.Save(Order)"
REPO_GET = "dotnet:shop.orders:Shop.Orders.OrderRepository.Get(int)"
REPO_ARCHIVE = "dotnet:shop.orders:Shop.Orders.OrderRepository.Archive(int)"
REPO_GET_BOOL = "dotnet:shop.orders:Shop.Orders.OrderRepository.Get(int,bool)"
ORDER_TYPE = "dotnet:shop.orders:Shop.Orders.Order"
PROJ_ORDERS, PROJ_WEB, PROJ_BILLING = "project:shop/src/Orders/Orders.csproj", "project:shop/src/Web/Web.csproj", "project:shop/src/Billing/Billing.csproj"
ST_SAVE, ST_GET, ST_ARCHIVE = "ibatis:Orders.SaveOrder", "ibatis:Orders.GetOrder", "ibatis:Orders.ArchiveOrder"

SAVE_SQL = "shop/db/StoredProcedures/usp_SaveOrder.sql"
MAP_XML, ORDERS_CS, WEB_CS = "shop/src/Orders/Maps/Orders.xml", "shop/src/Orders/Orders.cs", "shop/src/Web/Web.cs"


def usage(res: dict) -> dict:
    return {u["accessor"]: u for u in res["usage"]}


def chain(res: dict, accessor: str, root: str):
    """The chain from `root` to `accessor` as a list of (src, rel, dst) triples, or None."""
    edges = {e["edge_id"]: e for e in res["edges"]}
    for c in usage(res)[accessor]["chains"]:
        if c["root"] == root:
            return [(edges[i]["src"], edges[i]["rel"], edges[i]["dst"]) for i in c["edge_ids"]]
    return None


def check_usage(accessors, access, absent=()):
    def check(res):
        u, out = usage(res), []
        out += [f"missing accessor {a}" for a in accessors if a not in u]
        out += [f"unexpected accessor {a}" for a in absent if a in u]
        for a, rels in access.items():
            if a in u and u[a]["access"] != rels:
                out.append(f"{a} access {u[a]['access']}, expected {rels}")
        return out
    return check


def check_chain(accessor, root, expected):
    def check(res):
        if accessor not in usage(res):
            return [f"missing accessor {accessor}"]
        got = chain(res, accessor, root)
        return [] if got == expected else [f"chain {root} -> {accessor}: {got}, expected {expected}"]
    return check


def all_checks(*fns):
    return lambda res: [p for f in fns for p in f(res)]


def check_field(path: str, expected):
    def check(res):
        cur = res
        for part in path.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
        return [] if cur == expected else [f"{path} is {cur!r}, expected {expected!r}"]
    return check


def check_note(fragment: str):
    return lambda res: [] if any(fragment in n for n in res.get("query_notes", [])) else [f"no query note containing {fragment!r}: {res.get('query_notes')}"]


def check_unresolved(text: str, kind: str, file: str, line: int):
    def check(res):
        got = [(u["ref_text"], u["kind"], u["file"], u["line"]) for u in res.get("unresolved_references", [])]
        return [] if (text, kind, file, line) in got else [f"unresolved reference {(text, kind, file, line)} not in {got}"]
    return check


def check_paths(length: int, via: tuple):
    def check(res):
        got = {tuple(p["nodes"][1:-1]) for p in res["paths"]}
        out = []
        if res.get("shortest_length") != length:
            out.append(f"shortest_length {res.get('shortest_length')}, expected {length}")
        if tuple(via) not in got:
            out.append(f"no path through {via}: {sorted(got)}")
        return out
    return check


def check_depths(expected: dict):
    def check(res):
        got = {n["id"]: n.get("depth") for n in res["nodes"]}
        return [f"{k} at depth {got.get(k)}, expected {v}" for k, v in expected.items() if got.get(k) != v]
    return check


QUESTIONS: tuple[Q, ...] = (
    # ================================================================ SQL (real tsql + project-build adapters)
    Q("SQL-01", "SQL", "Which procedures, views and functions read or write dbo.Orders, and where in the source?", "table_usage", {"node": ORDERS, "chain_depth": 1},
      nodes=(SAVE_PROC, SUMMARY_VIEW), absent=(VENDOR_PROC,),
      cited=((SAVE_PROC, "READS", ORDERS, SAVE_SQL, 5), (SAVE_PROC, "WRITES", ORDERS, SAVE_SQL, 7), (SUMMARY_VIEW, "READS", ORDERS, "shop/db/Views/OrderSummary.sql", 3)),
      check=check_usage([SAVE_PROC, SUMMARY_VIEW], {SAVE_PROC: ["READS", "WRITES"], SUMMARY_VIEW: ["READS"]}, absent=(VENDOR_PROC,)),
      answer="usp_SaveOrder reads (line 5) and writes (line 7) dbo.Orders; the view OrderSummary reads it (OrderSummary.sql line 3). The vendor procedure is not listed."),
    Q("SQL-02", "SQL", "Does any vendor-supplied code write to dbo.Orders?", "table_usage", {"node": ORDERS, "include_vendor": True, "chain_depth": 1},
      nodes=(VENDOR_PROC,), cited=((VENDOR_PROC, "WRITES", ORDERS, "shop/third_party/VendorSync.sql", 3),),
      check=check_usage([VENDOR_PROC, SAVE_PROC], {VENDOR_PROC: ["WRITES"]}),
      answer="Yes: dbo.usp_VendorSync in third_party/VendorSync.sql line 3. It is hidden unless include_vendor is set."),
    Q("SQL-03", "SQL", "What does usp_SaveOrder read, write or execute?", "callees_of", {"node": SAVE_PROC, "rels": ["READS", "WRITES", "EXECUTES"]},
      nodes=(ORDERS, CUSTOMERS, INVOICES, AUDIT_PROC, FN_LINES), absent=(ORDERLINES,),
      cited=((SAVE_PROC, "EXECUTES", AUDIT_PROC, SAVE_SQL, 11), (SAVE_PROC, "READS", INVOICES, SAVE_SQL, 9), (SAVE_PROC, "EXECUTES", FN_LINES, SAVE_SQL, 10)),
      answer="Orders, Customers, billing.dbo.Invoices (cross-database, line 9), usp_Audit (line 11), fnLines (line 10). The dynamic-SQL read of OrderLines (line 14, regex, confidence 0.6) is below the default threshold."),
    Q("SQL-04", "SQL", "And with low-confidence evidence included, what else does usp_SaveOrder read?", "callees_of",
      {"node": SAVE_PROC, "rels": ["READS"], "min_confidence": 0.5}, nodes=(ORDERLINES,),
      cited=((SAVE_PROC, "READS", ORDERLINES, SAVE_SQL, 14),),
      check=lambda res: [] if next(e for e in res["edges"] if e["dst"] == ORDERLINES)["evidence_class"] == "regex" else ["the dynamic-SQL edge is not regex evidence"],
      answer="dbo.OrderLines, from the dynamic SQL string at line 14 (regex evidence, confidence 0.6): possible, not certain."),
    Q("SQL-05", "SQL", "Who executes usp_Audit?", "callers_of", {"node": AUDIT_PROC},
      nodes=(SAVE_PROC, "file:shop/db/Script.PostDeployment1.sql", "file:shop/scripts/adhoc.sql"),
      cited=((SAVE_PROC, "EXECUTES", AUDIT_PROC, SAVE_SQL, 11), ("file:shop/db/Script.PostDeployment1.sql", "EXECUTES", AUDIT_PROC, "shop/db/Script.PostDeployment1.sql", 5),
             ("file:shop/scripts/adhoc.sql", "EXECUTES", AUDIT_PROC, "shop/scripts/adhoc.sql", 5)),
      answer="usp_SaveOrder (line 11), the post-deployment script (line 5) and scripts/adhoc.sql (line 5)."),
    Q("SQL-06", "SQL", "What is the blast radius of changing dbo.Orders?", "impact_of", {"node": ORDERS},
      nodes=(SAVE_PROC, SUMMARY_VIEW, ORDERLINES, TRG, FN_LINES, FN_TOTAL), absent=(VENDOR_PROC,),
      cited=((ORDERLINES, "FOREIGN_KEY_TO", ORDERS, "shop/db/Tables/OrderLines.sql", 3), (TRG, "DEPENDS_ON", ORDERS, "shop/db/Triggers/trg_Orders.sql", 1)),
      check=check_depths({SAVE_PROC: 1, SUMMARY_VIEW: 1, ORDERLINES: 1, TRG: 1, FN_LINES: 2, FN_TOTAL: 2}),
      answer="Depth 1: usp_SaveOrder, OrderSummary, OrderLines (foreign key), trg_Orders. Depth 2: fnLines and fnOrderTotal (they read OrderLines). With the .NET and iBATIS layers: see CROSS-02."),
    Q("SQL-07", "SQL", "Which tables have a foreign key to dbo.Orders?", "neighbors", {"node": ORDERS, "direction": "in", "rels": ["FOREIGN_KEY_TO"]},
      nodes=(ORDERLINES,), cited=((ORDERLINES, "FOREIGN_KEY_TO", ORDERS, "shop/db/Tables/OrderLines.sql", 3),),
      answer="dbo.OrderLines (OrderLines.sql line 3, ALTER TABLE ... FOREIGN KEY)."),
    Q("SQL-08", "SQL", "Does usp_SaveOrder reach billing.dbo.Invoices, and how?", "trace_path", {"source": SAVE_PROC, "target": INVOICES},
      nodes=(INVOICES,), cited=((SAVE_PROC, "READS", INVOICES, SAVE_SQL, 9),), check=check_field("shortest_length", 1),
      answer="Directly: a read on line 9, through the SQLCMD variable $(OtherDb) that the project defaults to Billing."),
    Q("SQL-09", "SQL", "What columns does dbo.Orders have?", "neighbors", {"node": ORDERS, "direction": "out", "rels": ["HAS_COLUMN"]},
      nodes=("sqlcol:shop.dbo.orders.orderid", "sqlcol:shop.dbo.orders.customerid", "sqlcol:shop.dbo.orders.total", "sqlcol:shop.dbo.orders.created"),
      answer="OrderId, CustomerId, Total, Created."),
    Q("SQL-10", "SQL", "What did the parser fail to resolve in usp_SaveOrder?", "get_node", {"node": SAVE_PROC},
      check=all_checks(check_unresolved("dbo.usp_Missing", "sql_object_not_found", SAVE_SQL, 12)),
      answer="EXEC dbo.usp_Missing (line 12): not defined in the repository, so no edge was created; it is listed as unresolved instead of guessed."),
    Q("SQL-11", "SQL", "Which procedures read dbo.OrderLines? (default filters)", "table_usage", {"node": ORDERLINES, "chain_depth": 1},
      nodes=(FN_LINES, FN_TOTAL), absent=(SAVE_PROC,),
      cited=((FN_LINES, "READS", ORDERLINES, "shop/db/Functions/fnLines.sql", 1), (FN_TOTAL, "READS", ORDERLINES, "shop/db/Functions/fnOrderTotal.sql", 3)),
      answer="The functions fnLines and fnOrderTotal. usp_SaveOrder is not listed: its only read is dynamic SQL with confidence 0.6 (see SQL-04)."),

    # ================================================================ .NET (real codegraph + project-build adapters)
    Q("NET-01", ".NET", "Who calls OrderService.Place?", "callers_of", {"node": PLACE}, nodes=(POST,),
      cited=((POST, "CALLS", PLACE, WEB_CS, 9),), needs_dotnet=True, answer="OrderController.Post (Web.cs line 9)."),
    Q("NET-02", ".NET", "Everything that transitively calls OrderRepository.Save, up to 3 levels?", "callers_of", {"node": REPO_SAVE, "depth": 3},
      nodes=(PLACE, POST), cited=((PLACE, "CALLS", REPO_SAVE, ORDERS_CS, 41), (POST, "CALLS", PLACE, WEB_CS, 9)),
      check=check_depths({PLACE: 1, POST: 2}), needs_dotnet=True, answer="OrderService.Place (Orders.cs line 41), then OrderController.Post (Web.cs line 9)."),
    Q("NET-03", ".NET", "What does OrderController.Post call, transitively?", "callees_of", {"node": POST, "depth": 3},
      nodes=(PLACE, VALIDATE, REPO_SAVE, ST_SAVE), cited=((PLACE, "CALLS", REPO_SAVE, ORDERS_CS, 41), (REPO_SAVE, "CALLS", ST_SAVE, ORDERS_CS, 17)),
      check=check_depths({PLACE: 1, VALIDATE: 2, REPO_SAVE: 2, ST_SAVE: 3}), needs_dotnet=True,
      answer="Place; then Validate and Repository.Save; then the iBATIS statement Orders.SaveOrder (Orders.cs line 17)."),
    Q("NET-04", ".NET", "What is affected if OrderRepository.Get changes?", "impact_of", {"node": REPO_GET, "include_members": False},
      nodes=(FIND, SHOW), cited=((FIND, "CALLS", REPO_GET, ORDERS_CS, 46), (SHOW, "CALLS", FIND, WEB_CS, 14)),
      check=all_checks(check_depths({FIND: 1, SHOW: 2}), check_field("by_solution", [{"solution": "Shop", "count": 2, "by_kind": {"DotnetMethod": 2}}])),
      needs_dotnet=True, answer="Service.Find (depth 1) and OrderController.Show (depth 2), both in solution Shop."),
    Q("NET-05", ".NET", "Which projects reference the Orders project?", "dependents_of", {"node": PROJ_ORDERS}, nodes=(PROJ_WEB,), absent=(PROJ_BILLING,),
      cited=((PROJ_WEB, "REFERENCES_PROJECT", PROJ_ORDERS, "shop/src/Web/Web.csproj", 5),), answer="Only Web (a ProjectReference in Web.csproj); Billing does not."),
    Q("NET-06", ".NET", "Can Billing reach the Orders project through references?", "trace_path", {"source": PROJ_BILLING, "target": PROJ_ORDERS, "rels": ["REFERENCES_PROJECT"]},
      check=all_checks(check_field("paths", []), check_note("does not prove")),
      answer="No path was found; the answer says that is not proof (the graph only knows ProjectReferences it could read)."),
    Q("NET-07", ".NET", "Which methods use the Order type?", "neighbors", {"node": ORDER_TYPE, "direction": "in", "rels": ["USES_TYPE"]},
      nodes=(REPO_SAVE, REPO_GET, PLACE, FIND, VALIDATE, POST, SHOW), needs_dotnet=True, answer="Save, Get, Place, Find, Validate, Post, Show."),
    Q("NET-08", ".NET", "What does Get refer to? (ambiguous name)", "resolve_name", {"name": "Get"}, status="ambiguous",
      nodes=(REPO_GET, REPO_GET_BOOL), needs_dotnet=True,
      check=lambda res: [] if "node" not in res else ["an ambiguous name must not return a single node"],
      answer="Ambiguous: the overloads OrderRepository.Get(int) and Get(int,bool). The server lists both and picks neither."),
    Q("NET-09", ".NET", "Which types are members of the Web project?", "neighbors", {"node": PROJ_WEB, "direction": "in", "rels": ["MEMBER_OF_PROJECT"]},
      nodes=("dotnet:shop.web:Shop.Web.OrderController", "dotnet:shop.web:Shop.Web.ReportJob"), needs_dotnet=True, answer="OrderController and ReportJob."),

    # ================================================================ iBATIS (SYNTHETIC layer until Phase 5)
    Q("IBATIS-01", "iBATIS", "Which SQL object does iBATIS statement Orders.SaveOrder run, and who calls it?", "where_used_ibatis", {"node": "Orders.SaveOrder"},
      nodes=(ST_SAVE, SAVE_PROC, REPO_SAVE, PLACE, POST), needs_dotnet=True,
      cited=((ST_SAVE, "MAPS_TO", SAVE_PROC, MAP_XML, 4), (REPO_SAVE, "CALLS", ST_SAVE, ORDERS_CS, 17), (PLACE, "CALLS", REPO_SAVE, ORDERS_CS, 41), (POST, "CALLS", PLACE, WEB_CS, 9)),
      check=all_checks(check_depths({REPO_SAVE: 1, PLACE: 2, POST: 3}), check_field("total_callers", 3)),
      answer="It maps to and executes dbo.usp_SaveOrder (Orders.xml line 4). Called by OrderRepository.Save (Orders.cs line 17), reached from OrderService.Place and OrderController.Post."),
    Q("IBATIS-02", "iBATIS", "What does Orders.GetOrder read?", "where_used_ibatis", {"node": ST_GET, "caller_depth": 1},
      nodes=(SUMMARY_VIEW, REPO_GET), needs_dotnet=True,
      cited=((ST_GET, "READS", SUMMARY_VIEW, MAP_XML, 5), (REPO_GET, "CALLS", ST_GET, ORDERS_CS, 22)),
      check=lambda res: [] if not any(e["rel"] == "MAPS_TO" for e in res["edges"]) else ["the MAPS_TO edge (regex, 0.7) must be hidden at the default threshold"],
      answer="The view OrderSummary (Orders.xml line 5, READS, confidence 0.8). The MAPS_TO link to it is regex evidence at 0.7 and is hidden by default (IBATIS-05); called by OrderRepository.Get (Orders.cs line 22)."),
    Q("IBATIS-05", "iBATIS", "Does Orders.GetOrder also map to the view when lower-confidence links are allowed?", "where_used_ibatis",
      {"node": ST_GET, "caller_depth": 1, "min_confidence": 0.5}, nodes=(SUMMARY_VIEW,), needs_dotnet=True, cited=((ST_GET, "MAPS_TO", SUMMARY_VIEW, MAP_XML, 5),),
      check=lambda res: [] if next(e for e in res["edges"] if e["rel"] == "MAPS_TO")["confidence"] == 0.7 else ["MAPS_TO is not the 0.7 regex link"],
      answer="Yes: MAPS_TO the view OrderSummary, regex evidence, confidence 0.7 (the statement is `select * from dbo.OrderSummary`)."),
    Q("IBATIS-03", "iBATIS", "Which statement has no SQL object, and why?", "where_used_ibatis", {"node": ST_ARCHIVE},
      nodes=(ST_ARCHIVE, REPO_ARCHIVE, RUN), needs_dotnet=True,
      check=all_checks(check_field("sql_objects", []), check_unresolved("dbo.OrdersArchive", "sql_object_not_found", MAP_XML, 6), check_note("no edge to a SQL object")),
      cited=((REPO_ARCHIVE, "CALLS", ST_ARCHIVE, ORDERS_CS, 32), (RUN, "CALLS", REPO_ARCHIVE, WEB_CS, 22)),
      answer="Orders.ArchiveOrder updates dbo.OrdersArchive (Orders.xml line 6), which the SQL project does not define: reported as unresolved. Called by OrderRepository.Archive, reached from ReportJob.Run."),
    Q("IBATIS-04", "iBATIS", "How does the Orders.SaveOrder statement reach dbo.Orders?", "trace_path", {"source": ST_SAVE, "target": ORDERS},
      nodes=(SAVE_PROC,), check=check_paths(2, (SAVE_PROC,)),
      cited=((ST_SAVE, "EXECUTES", SAVE_PROC, MAP_XML, 4),),
      answer="Through dbo.usp_SaveOrder, which reads and writes dbo.Orders (two steps)."),

    # ================================================================ cross-technology chains
    Q("CROSS-01", "cross-technology", "Which application code ends up writing dbo.Orders, and by which chain?", "table_usage", {"node": ORDERS},
      needs_dotnet=True,
      cited=((SAVE_PROC, "WRITES", ORDERS, SAVE_SQL, 7),),
      check=all_checks(check_usage([SAVE_PROC, SUMMARY_VIEW], {SAVE_PROC: ["READS", "WRITES"]}),
                       check_chain(SAVE_PROC, POST, [(POST, "CALLS", PLACE), (PLACE, "CALLS", REPO_SAVE), (REPO_SAVE, "CALLS", ST_SAVE), (ST_SAVE, "EXECUTES", SAVE_PROC)]),
                       check_chain(SUMMARY_VIEW, SHOW, [(SHOW, "CALLS", FIND), (FIND, "CALLS", REPO_GET), (REPO_GET, "CALLS", ST_GET), (ST_GET, "READS", SUMMARY_VIEW)])),
      answer="usp_SaveOrder writes it: OrderController.Post -> OrderService.Place -> OrderRepository.Save -> iBATIS Orders.SaveOrder -> usp_SaveOrder. The view OrderSummary reads it, reached from OrderController.Show."),
    Q("CROSS-02", "cross-technology", "Blast radius of changing the view OrderSummary, four levels deep?", "impact_of", {"node": SUMMARY_VIEW, "depth": 4},
      needs_dotnet=True, nodes=(ST_GET, REPO_GET, FIND, SHOW),
      cited=((ST_GET, "READS", SUMMARY_VIEW, MAP_XML, 5), (SHOW, "CALLS", FIND, WEB_CS, 14)),
      check=check_depths({ST_GET: 1, REPO_GET: 2, FIND: 3, SHOW: 4}),
      answer="iBATIS Orders.GetOrder, OrderRepository.Get, OrderService.Find, OrderController.Show."),
    Q("CROSS-03", "cross-technology", "How does OrderController.Post reach dbo.Orders?", "trace_path", {"source": POST, "target": ORDERS},
      needs_dotnet=True, check=check_paths(5, (PLACE, REPO_SAVE, ST_SAVE, SAVE_PROC)),
      cited=((POST, "CALLS", PLACE, WEB_CS, 9), (SAVE_PROC, "READS", ORDERS, SAVE_SQL, 5)),
      answer="Post -> Place -> Repository.Save -> iBATIS Orders.SaveOrder -> usp_SaveOrder -> dbo.Orders (five steps; the last step is shown once although the procedure both reads and writes the table)."),
    Q("CROSS-04", "cross-technology", "Which application entry points can reach the function fnLines (which reads OrderLines)?", "table_usage", {"node": ORDERLINES},
      needs_dotnet=True, nodes=(FN_LINES, FN_TOTAL),
      check=all_checks(check_usage([FN_LINES, FN_TOTAL], {FN_LINES: ["READS"], FN_TOTAL: ["READS"]}),
                       check_chain(FN_LINES, POST, [(POST, "CALLS", PLACE), (PLACE, "CALLS", REPO_SAVE), (REPO_SAVE, "CALLS", ST_SAVE), (ST_SAVE, "EXECUTES", SAVE_PROC),
                                                    (SAVE_PROC, "EXECUTES", FN_LINES)])),
      cited=((FN_LINES, "READS", ORDERLINES, "shop/db/Functions/fnLines.sql", 1),),
      answer="OrderController.Post, through iBATIS Orders.SaveOrder and usp_SaveOrder (which executes fnLines at line 10)."),

    # ================================================================ trust, completeness and honesty
    Q("TRUST-01", "trust", "Is dbo.Orders ambiguous? (the same name in two databases)", "resolve_name", {"name": "dbo.Orders"}, status="ok", nodes=(ORDERS,),
      check=check_field("node.id", ORDERS), answer="No: only shop.dbo.orders exists in this repository, so the name resolves to one node."),
    Q("TRUST-02", "trust", "How complete is the graph? What could not be linked or parsed?", "graph_stats", {},
      check=lambda res: [] if res["coverage"]["parse_failures_by_producer"] and any(u["kind"] == "sql_object_not_found" for u in res["coverage"]["unresolved_references"]) else
      [f"coverage does not report failures: {res['coverage']}"],
      answer="Parse failures (a duplicate CREATE) and unresolved references (objects the repository does not define) are counted per producer; an empty answer elsewhere is not proof of absence."),
    Q("TRUST-03", "trust", "What does a missing caller mean? (a procedure nothing calls)", "callers_of", {"node": "sqlproc:shop.dbo.usp_orphan"},
      check=all_checks(check_field("total_found", 0), check_note("no edges under these relationship types and filters")),
      answer="Nothing in the graph calls it under the default filters; the answer says so and does not claim it is unused."),
)

BY_ID = {q.id: q for q in QUESTIONS}
assert len(BY_ID) == len(QUESTIONS), "duplicate question ids"
