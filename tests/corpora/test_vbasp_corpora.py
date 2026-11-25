"""The vb6-asp adapter on real, license-gated corpora: QuickerSite (classic ASP, MIT) and VBCorLib (VB6, MIT).

Floors, independent counts (regular expressions written separately from the adapter) and exact facts checked by hand on the pinned commits.
Neither corpus holds an ASP page that calls a VB6 class: QuickerSite is ASP with VBScript classes and ADO, VBCorLib is a VB6 library. The
page-to-COM-to-class-to-SQL chain is therefore tested on a synthetic repository (tests/e2e/test_vbasp_pipeline.py) and measured in
tests/asp-vb6-eval. Accuracy sampling is in designs/asp-vb6-accuracy.md.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import fetch
from legacy_graph import config, loader, orchestrator
from legacy_graph.adapters.vbasp import adapter


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def run(tech: str, name: str, tmp: Path):
    c = fetch.fetch_technology(tech)
    st = adapter.run(name, c.path, tmp / name)
    rd = lambda n: [json.loads(x) for x in (tmp / name / n).read_text(encoding="utf-8").splitlines()]
    return st, {n["id"]: n for n in rd("nodes.jsonl")}, rd("edges.jsonl"), rd("unresolved.jsonl"), rd("errors.jsonl"), c


def pipeline(tech: str, name: str, tmp: Path):
    c = fetch.fetch_technology(tech)
    tmp.mkdir(parents=True, exist_ok=True)
    cfgp = tmp / "config.json"
    cfgp.write_text(json.dumps({"version": 1, "output": {"dir": str(tmp / "out"), "keep_intermediate": True},
                                "repositories": [{"name": name, "path": str(c.path)}],
                                "adapters": [{"builtin": "project-build"}, {"builtin": "vb6-asp"}]}), encoding="utf-8")
    return orchestrator.run_build(config.load_config(cfgp)), c


def count_edges(edges, rel):
    return {(e["from"], e["to"]): e for e in edges if e["rel"] == rel}


# ---- QuickerSite

@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["classic_asp_vbscript"])
def test_quickersite_counts_against_independent_regular_expressions(tech, corpus_verdict, tmp_path):
    st, nodes, edges, unres, errors, c = run(tech, "qs", tmp_path)
    files = sorted(c.path.rglob("*.asp"))
    assert len(files) == 394 and st["asp_pages"] + st["asp_includes"] == 394 and errors == []
    text = {f: read(f) for f in files}
    # every #include directive is found, in every context
    assert st["include_directives"] == sum(len(re.findall(r"<!--\s*#\s*include\s+(?:file|virtual)\s*=", t, re.I)) for t in text.values()) == 1266
    assert len(count_edges(edges, "INCLUDES")) >= 1250 and not [u for u in unres if u["kind"] in ("missing_include", "include_ambiguous", "unexpanded_include")]
    # CreateObject with a literal: all of them, except the ones inside VBScript comments
    rx = re.compile(r"""createobject\s*\(\s*"[^"]+"\s*\)""", re.I)
    live = sum(len(rx.findall(line)) for t in text.values() for line in t.split("\n") if not line.lstrip().startswith("'"))
    assert st["createobject_literal"] == live == 274 and "createobject_late_bound" not in st
    # class definitions: `Class name` at the start of a line or of a code block
    cls = re.compile(r"(?:^|<%)[ \t]*class[ \t]+\w+[ \t]*(?:$|'|%>)", re.I | re.M)
    assert st["vbscript_classes"] == sum(len(cls.findall(t)) for t in text.values()) == 102
    # every procedure node sits on a line that really is a Sub, Function or Property header
    header = re.compile(r"(?:function|sub|property\s+(?:get|let|set))\s+\[?(\w+)", re.I)
    procs = [n for n in nodes.values() if n["label"] == "VbProcedure"]
    assert len(procs) == 1286 and st["procedures"] == 1297
    for n in procs:
        line = text[c.path / n["file"].split("/", 1)[1]].split("\n")[n["line"] - 1]
        m = header.search(line)
        assert m and m.group(1).casefold() == n["props"]["name"].casefold(), (n["id"], line)


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["classic_asp_vbscript"])
def test_quickersite_facts_checked_by_hand(tech, corpus_verdict, tmp_path):
    st, nodes, edges, unres, errors, c = run(tech, "qs", tmp_path)
    inc, calls, inst = count_edges(edges, "INCLUDES"), count_edges(edges, "CALLS"), count_edges(edges, "INSTANTIATES")
    # default.asp: <!-- #include file="asp/begin.asp"--> on line 1 and process.asp on line 3
    assert nodes["asp:qs/default.asp"]["label"] == "AspPage"
    assert inc[("asp:qs/default.asp", "aspinc:qs/asp/begin.asp")]["evidence"]["line"] == 1
    assert inc[("asp:qs/default.asp", "aspinc:qs/asp/process.asp")]["evidence"]["line"] == 3
    # asp/includes/database.asp: class cls_Database and its ADO connection
    db = "vbs:qs/asp/includes/database.asp:cls_Database"
    assert nodes[db]["label"] == "VbsClass"
    assert {n["props"]["name"] for n in nodes.values() if n["label"] == "VbProcedure" and n["props"].get("owner") == db} >= {
        "Class_Initialize", "Execute", "GetDynamicRS", "getConn", "getConnLabels"}
    assert inst[("vbproc:qs/asp/includes/database.asp:cls_Database.getConn", "com:adodb.connection")]["evidence"]["line"] == 44
    # rss.asp line 23: set rs=db.execute("select iId from tblPage where ...") calls the class method and reads tblPage
    e = calls[("asp:qs/rss.asp", "vbproc:qs/asp/includes/database.asp:cls_Database.Execute")]
    assert e["evidence"]["line"] == 23 and e["confidence"] == 0.8
    assert ("vbproc:qs/asp/includes/database.asp:cls_Database.Execute" not in {u["from"] for u in unres if u["kind"].startswith("sql_")})
    sql = {(u["from"], u["kind"], u["text"], u["line"]) for u in unres if u["kind"].startswith("sql_")}
    assert ("asp:qs/rss.asp", "sql_read", "tblPage", 23) in sql
    assert ("asp:qs/asp/ad_monitor.asp", "sql_write", "tblMonitor", 10) in sql and ("asp:qs/asp/ad_monitor.asp", "sql_write", "tblCustomer", 6) in sql
    assert len(sql) >= 495 and st["sql_sites"] == 508
    # GetFileExtension is defined in three files; the pages that include two of them cannot say which one they call
    amb = {(u["from"], u["text"]) for u in unres if u["kind"] == "call_ambiguous"}
    assert ("asp:qs/asp/bs_editcode.asp", "GetFileExtension") in amb and ("aspinc:qs/asp/begin.asp", "GetFileExtension") in amb and len(amb) == 11
    # third-party components are unresolved ProgIDs, system ones are not
    pids = {u["text"] for u in unres if u["kind"] == "com_instantiate"}
    assert {"aspZip.EasyZIP", "Persits.MailSender", "jmail.message", "SMTPsvg.Mailer", "CDONTS.NewMail"} <= pids
    # page references: literal and resolving only
    assert calls[("asp:qs/backsite/default.asp", "asp:qs/asp/bs_login.asp")]["evidence"]["snippet"] == 'Response.Redirect "../asp/bs_login.asp"'
    assert st["page_refs_resolved"] >= 280 and st["page_refs_built_at_run_time"] >= 30
    for edge in edges:
        assert edge["evidence_class"] in ("parser", "regex", "structural") and 0 < edge["confidence"] <= 1


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["classic_asp_vbscript"])
def test_quickersite_through_the_pipeline_links_what_it_can_and_lists_the_rest(tech, corpus_verdict, tmp_path):
    res, c = pipeline(tech, "qs", tmp_path)
    assert res.assembled.rejections == []
    con = loader.open_readonly(res.layout.db)
    try:
        kinds = dict(con.execute("SELECT kind, count(*) FROM unresolved GROUP BY kind").fetchall())
    finally:
        con.close()
    assert kinds["sql_object_not_found"] == 508 and "sql_object_ambiguous" not in kinds       # the repository ships no schema: truthful
    assert kinds["progid_not_found"] == 5 and kinds["call_ambiguous"] == 11 and "com_instantiate" not in kinds
    assert res.coverage["linkers"]["com"]["system_progids"] == 269


# ---- VBCorLib

def vbcorlib_projects(root: Path):
    out = {}
    for p in sorted(root.rglob("*.vbp")):
        t = read(p)
        name = re.search(r'^Name="?([^"\n]*)"?', t, re.M)
        typ = re.search(r"^Type=(\w+)", t, re.M)
        out[p.relative_to(root).as_posix()] = (name.group(1) if name else None, typ.group(1) if typ else None,
                                               re.findall(r"^Class=([^;\n]+);\s*(.+)$", t, re.M), p)
    return out


def class_attrs(path: Path) -> tuple[str, bool, bool]:
    t = read(path)
    return (re.search(r'Attribute VB_Name\s*=\s*"([^"]+)"', t).group(1), re.search(r"Attribute VB_Exposed\s*=\s*True", t) is not None,
            re.search(r"Attribute VB_Creatable\s*=\s*True", t) is not None)


def find_member(root: Path, project: Path, rel: str) -> Path | None:
    p = project.parent / rel.strip().replace("\\", "/")
    if p.is_file():
        return p
    low = {q.name.lower(): q for q in project.parent.rglob("*") if q.is_file()}
    return low.get(p.name.lower())


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["vb6_com"])
def test_vbcorlib_progids_follow_the_vb6_rule_project_name_dot_class(tech, corpus_verdict, tmp_path):
    st, nodes, edges, unres, errors, c = run(tech, "vb", tmp_path)
    assert errors == [] and st["vb6_modules"] == 73 and st["scopes"] == 36
    # independent derivation: creatable = VB_Creatable and VB_Exposed true in an ActiveX DLL/EXE project; ProgID = project Name + VB_Name
    expect: dict[tuple[str, str], str] = {}
    for key, (pname, ptype, classes, p) in vbcorlib_projects(c.path).items():
        for _entry, rel in classes:
            f = find_member(c.path, p, rel)
            if f is None:
                continue
            name, exposed, creatable = class_attrs(f)
            if exposed and creatable and ptype in ("OleDll", "OleExe"):
                expect[(key, name)] = f"{pname}.{name}"
    got = {(n["id"].split(":", 1)[1].split(":")[0].split("/", 1)[1], n["props"]["name"]): n["props"]["progid"]
           for n in nodes.values() if n["label"] == "Vb6Class" and n["props"].get("progid")}
    assert got == expect and len(expect) == st["vb6_progids_exposed"] == 284
    exposes = count_edges(edges, "EXPOSES")
    assert len(exposes) == 284 and all(e["evidence_class"] == "config" for e in exposes.values())
    # the two builds of the library are two projects with the same Name: every one of their ProgIDs is claimed twice
    corlib = [k for k, v in vbcorlib_projects(c.path).items() if v[0] == "CorLib"]
    assert sorted(corlib) == ["Source/CorLib/CorLib.Build.vbp", "Source/CorLib/CorLib.vbp"]
    assert ("vb6:vb/Source/CorLib/CorLib.vbp:ArrayList", "com:corlib.arraylist") in exposes and ("vb6:vb/Source/CorLib/CorLib.Build.vbp:ArrayList", "com:corlib.arraylist") in exposes


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["vb6_com"])
def test_vbcorlib_qualified_type_names_are_project_name_dot_class(tech, corpus_verdict, tmp_path):
    """Evidence for the ProgID rule from the corpus itself: `As CorLib.Stream` in a project that references CorLib.vbp (Name="CorLib")
    names the class `Stream` of that project. 27 of the 31 qualified names are classes; the other 4 are two Enums."""
    c = fetch.fetch_technology(tech)
    projects = vbcorlib_projects(c.path)
    exposed = set()
    for _e, rel in projects["Source/CorLib/CorLib.vbp"][2]:
        f = find_member(c.path, projects["Source/CorLib/CorLib.vbp"][3], rel)
        if f is not None:
            name, ex, _cr = class_attrs(f)
            if ex:
                exposed.add(name.casefold())
    qual = re.compile(r"\b(?:As|New)\s+CorLib\.(\w+)", re.I)
    names = [m.group(1) for f in sorted(c.path.rglob("*.cls")) + sorted(c.path.rglob("*.bas")) for m in qual.finditer(read(f))]
    assert len(names) == 31
    outside = sorted({n for n in names if n.casefold() not in exposed})
    assert outside == ["ResourceTypes", "SeekOrigin"]
    enums = "".join(read(f) for f in c.path.rglob("*") if f.suffix.lower() in (".cls", ".bas"))
    assert all(re.search(rf"\bEnum\s+{n}\b", enums) for n in outside)                  # both are Enums declared in the library, not classes


@pytest.mark.corpus
@pytest.mark.parametrize("tech", ["vb6_com"])
def test_vbcorlib_resolution_and_the_pipeline(tech, corpus_verdict, tmp_path):
    st, nodes, edges, unres, errors, c = run(tech, "vb", tmp_path / "a")
    assert st["vb6_classes"] == 940 and st["procedures"] == 23901 and st["vb6_files_without_project"] == 16 and st["vb6_members_not_read"] == 15
    calls = count_edges(edges, "CALLS")
    assert len(calls) > 25000 and len(count_edges(edges, "INSTANTIATES")) > 2000 and len(count_edges(edges, "IMPLEMENTS")) > 1000
    # class-level resolution, spot checks (file and line read by hand): `Set Calendar_AddMonths = AddMonths(Time, Months)`
    e = calls[("vbproc:vb/Source/CorLib/CorLib.vbp:HebrewCalendar.Calendar_AddMonths", "vbproc:vb/Source/CorLib/CorLib.vbp:HebrewCalendar.AddMonths")]
    assert e["evidence"]["line"] == 953 and e["confidence"] == 0.9
    # a Public Sub of a .bas module is global to its project: `Throw Cor.NewArgumentException(...)` in a class calls ExceptionManagement.Throw
    assert ("vbproc:vb/Source/CorLib/CorLib.vbp:UTF7Encoding.ThrowDecoderSmallConversionBuffer", "vbproc:vb/Source/CorLib/CorLib.vbp:ExceptionManagement.Throw") in calls
    # SimplyVBUnit's types come from a type library the repository does not hold: unresolved, never guessed
    res, _ = pipeline(tech, "vb", tmp_path / "b")
    assert res.assembled.rejections == []
    con = loader.open_readonly(res.layout.db)
    try:
        kinds = dict(con.execute("SELECT kind, count(*) FROM unresolved GROUP BY kind").fetchall())
        members = con.execute("SELECT count(*) FROM v_edges_named WHERE rel='MEMBER_OF_PROJECT' AND src_key LIKE 'vb6:%'").fetchone()[0]
    finally:
        con.close()
    assert kinds["late_bound_createobject"] == 6 and kinds["progid_not_found"] == 4 and "sql_object_not_found" not in kinds
    assert members == 997 == 940 + 73 - 16                                              # every class and module, except the 16 files no project lists
