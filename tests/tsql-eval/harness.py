import re, time, json, sys, logging, warnings
warnings.filterwarnings("ignore")
logging.disable(logging.CRITICAL)
import corpus

# ---------- shared preprocessing (same for every library) ----------
def preprocess(sql):
    out = []
    for line in sql.splitlines():
        if re.match(r"^\s*:(setvar|r|on error|connect|out|ed)\b", line, re.I):
            continue
        out.append(line)
    sql = "\n".join(out)
    sql = re.sub(r"\$\((\w+)\)", r"__\1__", sql)
    return sql

def split_go(sql):
    return [b for b in re.split(r"^\s*GO\s*(?:\d+\s*)?$", sql, flags=re.I | re.M) if b.strip()]

def norm(name):
    if not name: return None
    n = name.strip().split(".")[-1].strip("[]\"` ").lower()
    if n.startswith("#") or n.startswith("@") or not n or "(" in n or ")" in n or " " in n: return None
    return n

def result():
    return dict(refs=set(), writes=set(), execs=set(), degraded=0, errors=[])

# ---------- sqlglot ----------
def run_sqlglot(sql):
    import sqlglot
    from sqlglot import exp
    r = result()
    for b in split_go(sql):
        try:
            trees = sqlglot.parse(b, read="tsql")
        except Exception as e:
            r["degraded"] += 1; r["errors"].append("ParseError: " + str(e).splitlines()[0][:90]); continue
        for t in trees:
            if t is None: continue
            cte = {c.alias.lower() for c in t.find_all(exp.CTE)}
            if any(isinstance(n, exp.Command) and n.name.upper() not in ("GRANT","DENY","REVOKE") for n in t.walk()):
                r["degraded"] += 1
            for tb in t.find_all(exp.Table):
                if tb.find(exp.Parameter) or isinstance(tb.this, exp.Parameter): continue
                n = tb.name if not isinstance(tb.this, (exp.Anonymous, exp.Func)) else tb.this.name
                n = norm(n)
                if n and n not in cte: r["refs"].add(n)
            for node in t.walk():
                tgt = None
                if isinstance(node, (exp.Insert, exp.Update, exp.Delete, exp.Merge)):
                    tgt = node.this
                if isinstance(tgt, exp.Schema): tgt = tgt.this
                if isinstance(tgt, exp.Table):
                    n = norm(tgt.name)
                    if n: r["writes"].add(n)
                if isinstance(node, exp.Execute):
                    n = norm(node.this.sql(dialect="tsql")) if node.this is not None else None
                    if n: r["execs"].add(n)
                if isinstance(node, exp.Command) and node.name.upper() in ("EXEC", "EXECUTE"):
                    m = re.match(r"\s*(?:@\w+\s*=\s*)?([\w\[\].#]+)", str(node.expression.this if node.expression else ""))
                    if m:
                        n = norm(m.group(1))
                        if n: r["execs"].add(n)
    r["refs"] |= r["execs"]
    return r

# ---------- sqlfluff ----------
_flf = None
def run_sqlfluff(sql):
    global _flf
    from sqlfluff.core import Linter
    if _flf is None: _flf = Linter(dialect="tsql")
    r = result()
    for b in split_go(sql):
        try:
            p = _flf.parse_string(b.strip() + "\n")
        except Exception as e:
            r["degraded"] += 1; r["errors"].append("Exception: " + str(e)[:90]); continue
        tree = p.tree
        if tree is None:
            r["degraded"] += 1; r["errors"].append("no tree"); continue
        unp = list(tree.recursive_crawl("unparsable"))
        if unp or any(v for v in p.violations):
            r["degraded"] += 1
            r["errors"].append("unparsable/violation: " + (unp[0].raw.strip()[:70].replace("\n"," ") if unp else str(p.violations[0])[:70]))
        ctes = {c.raw.lower() for s in tree.recursive_crawl("common_table_expression") for c in list(s.recursive_crawl("identifier"))[:1]}
        al = set()   # aliases (UPDATE c ... FROM t AS c): a bare alias is not a table
        for ae in tree.recursive_crawl("alias_expression"):
            w = ae.raw.split()
            if w: al.add(norm(w[-1]))
        for tr in tree.recursive_crawl("table_reference"):
            n = norm(tr.raw)
            if n and n not in ctes and not ("." not in tr.raw and n in al): r["refs"].add(n)
        for fn in tree.recursive_crawl("function_name"):
            n = norm(fn.raw)
            if n and "." in fn.raw: r["refs"].add(n)
        for st in tree.recursive_crawl("insert_statement", "update_statement", "delete_statement", "merge_statement", "truncate_table", "create_table_statement"):
            trs = list(st.recursive_crawl("table_reference"))
            if trs:
                n = norm(trs[0].raw)
                if n and not ("." not in trs[0].raw and n in al): r["writes"].add(n)
        for ex in tree.recursive_crawl("execute_script_statement"):
            for o in ex.recursive_crawl("object_reference", "procedure_name", "function_name"):
                n = norm(o.raw)
                if n: r["execs"].add(n); break
    r["refs"] |= r["execs"]
    return r

# ---------- sqloxide (sqlparser-rs, MSSQL dialect) ----------
def run_sqloxide(sql):
    import sqloxide
    r = result()
    for b in split_go(sql):
        try:
            ast = sqloxide.parse_sql(sql=b, dialect="mssql")
        except Exception as e:
            r["degraded"] += 1; r["errors"].append("ParseError: " + str(e).splitlines()[0][:90]); continue
        try:
            rels = sqloxide.extract_relations(ast)
            for rel in rels:
                n = norm(".".join((p.get("Identifier") or p)["value"] for p in rel))
                if n: r["refs"].add(n)
        except Exception as e:
            r["errors"].append("extract_relations: " + str(e)[:60])
        def walk(o):
            if isinstance(o, dict):
                for k, v in o.items():
                    if k in ("Insert",) and isinstance(v, dict):
                        t = v.get("table_name") or v.get("table")
                        try:
                            nm = t if isinstance(t, list) else (t.get("ObjectName") or t.get("Table",{}).get("table_name") if isinstance(t, dict) else None)
                            parts = [p["value"] if isinstance(p, dict) and "value" in p else p.get("Identifier",{}).get("value") for p in (nm or [])]
                            n = norm(".".join([x for x in parts if x]))
                            if n: r["writes"].add(n)
                        except Exception: pass
                    walk(v)
            elif isinstance(o, list):
                for i in o: walk(i)
        walk(ast)
    return r

# ---------- sqllineage ----------
def run_sqllineage(sql):
    from sqllineage.runner import LineageRunner
    r = result()
    for b in split_go(sql):
        try:
            lr = LineageRunner(b, dialect="tsql")
            for t in lr.source_tables: n = norm(str(t)); n and r["refs"].add(n)
            for t in lr.target_tables:
                n = norm(str(t))
                if n: r["refs"].add(n); r["writes"].add(n)
        except Exception as e:
            r["degraded"] += 1; r["errors"].append(type(e).__name__ + ": " + str(e).splitlines()[0][:80] if str(e) else type(e).__name__)
    return r

# ---------- token-scan baseline (no parser; regex state machine) ----------
_ID = r"((?:(?:\[[^\]]+\]|\"[^\"]+\"|[\w$#@]+)\s*\.\s*){0,3}(?:\[[^\]]+\]|\"[^\"]+\"|[\w$#@]+))"
def run_tokscan(sql):
    r = result()
    s = re.sub(r"--[^\n]*", " ", sql)
    s = re.sub(r"/\*.*?\*/", " ", s, flags=re.S)
    s = re.sub(r"N?'(?:[^']|'')*'", "''", s)
    ctes = {m.lower() for m in re.findall(r"(?:\bWITH|,)\s*(\w+)\s*(?:\([^)]*\))?\s+AS\s*\(", s, re.I)}
    # built-in table-valued functions / XML methods and keywords are never objects
    skip = {"select","set","values","inserted","deleted","as","with","openquery","openrowset","openjson","openxml",
            "opendatasource","string_split","generate_series","nodes","value","query","exist","modify"}
    # aliases: "AS x" and a bare alias after a table in FROM/JOIN
    _stop = r"(?!(?:ON|WHERE|JOIN|INNER|LEFT|RIGHT|FULL|OUTER|CROSS|GROUP|ORDER|UNION|WITH|SET|OPTION|HAVING|WHEN|USING|NATURAL|PIVOT|UNPIVOT|FOR|OUTPUT|AS)\b)"
    aliases = {a.lower() for a in re.findall(r"\bAS\s+\[?(\w+)\]?", s, re.I)}
    for m in re.finditer(r"\b(?:FROM|JOIN)\s+" + _ID + r"\s+" + _stop + r"\[?(\w+)\]?", s, re.I):
        aliases.add(m.group(2).lower())
    def add(bucket, name):
        n = norm(name)
        bare = "." not in name.strip()
        if n and n not in ctes and n not in skip and not (bare and n in aliases and bucket != "execs"):
            r[bucket].add(n); r["refs"].add(n)
    for m in re.finditer(r"\b(?:FROM|JOIN|APPLY)\s+" + _ID, s, re.I):
        pre = s[max(0, m.start()-12):m.start()].upper()
        if "FETCH NEXT" in (pre + s[m.start():m.start()+10].upper()) or "FETCH" in pre: continue
        add("refs", m.group(1))
    for m in re.finditer(r"\b(?:INSERT\s+(?:INTO\s+)?|UPDATE\s+|DELETE\s+(?:FROM\s+)?|MERGE\s+(?:INTO\s+)?|TRUNCATE\s+TABLE\s+|INTO\s+|CREATE\s+TABLE\s+|ALTER\s+TABLE\s+|CREATE\s+(?:UNIQUE\s+)?(?:NONCLUSTERED\s+|CLUSTERED\s+)?INDEX\s+\w+\s+ON\s+)" + _ID, s, re.I):
        add("writes", m.group(1))
    for m in re.finditer(r"\bREFERENCES\s+" + _ID, s, re.I): add("refs", m.group(1))
    for m in re.finditer(r"\b(?:EXEC|EXECUTE)\s+(?:@\w+\s*=\s*)?" + _ID, s, re.I): add("execs", m.group(1))
    for m in re.finditer(r"\bNEXT\s+VALUE\s+FOR\s+" + _ID, s, re.I): add("refs", m.group(1))
    for m in re.finditer(r"\bCROSS\s+APPLY\s+" + _ID + r"\s*\(", s, re.I): add("execs", m.group(1))
    # calls to schema-qualified user-defined functions: [schema].[fn](...) in expressions
    nocall = {"insert","into","table","references","on","index","view","procedure","proc","function","trigger","exec",
              "execute","from","join","apply","update","delete","merge","using","as","by","constraint","key","unique",
              "primary","foreign","values","type","synonym","sequence","for","schema","with","add","alter","create","drop"}
    for m in re.finditer(r"(?<![\w\]\.@])((?:\[[^\]]+\]|\w+)\s*\.\s*(?:\[[^\]]+\]|\w+))\s*\(", s):
        prev = re.search(r"(\w+)\s*$", s[max(0, m.start() - 40):m.start()])   # short window: never rescan the file prefix
        first = norm(m.group(1).split(".")[0])
        if prev and prev.group(1).lower() in nocall: continue
        if first in aliases or first in ctes: continue
        add("execs", m.group(1))
    return r

LIBS = {"sqlglot": run_sqlglot, "sqlfluff": run_sqlfluff, "sqloxide": run_sqloxide, "sqllineage": run_sqllineage, "tokscan": run_tokscan}

def score(exp_, got):
    ex = exp_["reads"] | exp_["writes"] | exp_["execs"]
    tp = len(ex & got["refs"]); fn = len(ex - got["refs"]); fp = len(got["refs"] - ex)
    return tp, fn, fp

DECL_RE = re.compile(r"CREATE\s+(?:OR\s+ALTER\s+)?(?:PROCEDURE|PROC|FUNCTION|VIEW|TRIGGER|SYNONYM|SEQUENCE|TYPE|SCHEMA)\s+([\w\[\].$]+)", re.I)


def evaluate(lib, verbose=False):
    """Run one library over the synthetic corpus and return totals (tp/fn/fp of references, writes, execs, clean/degraded)."""
    fn = LIBS[lib]
    T = dict(tp=0, fn=0, fp=0, clean=0, degraded=0, wtp=0, wfn=0, etp=0, efn=0)
    t0 = time.time()
    for name, s in corpus.S.items():
        sql = preprocess(s["sql"])
        try:
            got = fn(sql)
        except Exception as e:
            got = result(); got["degraded"] = 1; got["errors"].append("CRASH " + type(e).__name__ + str(e)[:60])
        drop = {norm(m) for m in DECL_RE.findall(sql)} | {"inserted", "deleted"}
        for k in ("refs", "writes", "execs"):
            got[k] = got[k] - drop
        tp, fnn, fp = score(s, got)
        T["tp"] += tp; T["fn"] += fnn; T["fp"] += fp
        T["wtp"] += len(s["writes"] & got["writes"]); T["wfn"] += len(s["writes"] - got["writes"])
        T["etp"] += len(s["execs"] & got["execs"]); T["efn"] += len(s["execs"] - got["execs"])
        ok = got["degraded"] == 0
        T["clean" if ok else "degraded"] += 1
        if verbose:
            expected = s["reads"] | s["writes"] | s["execs"]
            print(f"{'ok ' if ok else 'DEG'} {name:28s} missing={sorted(expected - got['refs'])} extra={sorted(got['refs'] - expected)} "
                  f"{('| ' + got['errors'][0]) if got['errors'] else ''}")
    T["secs"] = round(time.time() - t0, 2)
    return T


if __name__ == "__main__":
    which = sys.argv[1:] or list(LIBS)
    summary = {}
    for lib in which:
        print(f"\n================ {lib} ================")
        summary[lib] = evaluate(lib, verbose=True)
        print(lib, summary[lib])
    print("\nSUMMARY"); print(json.dumps(summary, indent=1))
