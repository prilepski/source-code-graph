"""Token-based T-SQL scanner: definitions, columns, foreign keys and references, from the token stream (never from raw text).

It is a scanner, not a full parser: it understands DDL structure (CREATE TABLE/VIEW/PROCEDURE/FUNCTION/TRIGGER and their column
lists, constraints and options) and recognises references by the keyword that introduces them (FROM, JOIN, APPLY, INSERT, UPDATE,
DELETE, MERGE, TRUNCATE, INTO, EXEC, schema-qualified function calls, NEXT VALUE FOR). It does not resolve aliases of columns,
evaluate expressions or follow control flow. Whatever it finds is reported with `engine="scan"`; the adapter decides how much to
trust it (see merge.py). Names are returned as written; resolving them against the repository is a later step.
"""
from __future__ import annotations

import re

from .facts import Column, Definition, FileFacts, ForeignKey, Ref
from .lexer import Tok, tokenize
from .preprocess import RawBatch

RESERVED = set("""ADD ALL ALTER AND ANY AS ASC AUTHORIZATION BACKUP BEGIN BETWEEN BREAK BROWSE BULK BY CASCADE CASE CHECK CHECKPOINT
CLOSE CLUSTERED COALESCE COLLATE COLUMN COMMIT COMPUTE CONSTRAINT CONTAINS CONTAINSTABLE CONTINUE CONVERT CREATE CROSS CURRENT
CURRENT_DATE CURRENT_TIME CURRENT_TIMESTAMP CURRENT_USER CURSOR DATABASE DBCC DEALLOCATE DECLARE DEFAULT DELETE DENY DESC DISK
DISTINCT DISTRIBUTED DOUBLE DROP DUMP ELSE END ERRLVL ESCAPE EXCEPT EXEC EXECUTE EXISTS EXIT EXTERNAL FETCH FILE FILLFACTOR FOR
FOREIGN FREETEXT FREETEXTTABLE FROM FULL FUNCTION GOTO GRANT GROUP HAVING HOLDLOCK IDENTITY IDENTITY_INSERT IDENTITYCOL IF IN INDEX
INNER INSERT INTERSECT INTO IS JOIN KEY KILL LEFT LIKE LINENO LOAD MERGE NATIONAL NOCHECK NONCLUSTERED NOT NULL NULLIF OF OFF
OFFSETS ON OPEN OPENDATASOURCE OPENQUERY OPENROWSET OPENXML OPTION OR ORDER OUTER OVER PERCENT PIVOT PLAN PRECISION PRIMARY PRINT
PROC PROCEDURE PUBLIC RAISERROR READ READTEXT RECONFIGURE REFERENCES REPLICATION RESTORE RESTRICT RETURN REVERT REVOKE RIGHT
ROLLBACK ROWCOUNT ROWGUIDCOL RULE SAVE SCHEMA SECURITYAUDIT SELECT SESSION_USER SET SETUSER SHUTDOWN SOME STATISTICS SYSTEM_USER
TABLE TABLESAMPLE TEXTSIZE THEN TO TOP TRAN TRANSACTION TRIGGER TRUNCATE TSEQUAL UNION UNIQUE UNPIVOT UPDATE UPDATETEXT USE USER
VALUES VARYING VIEW WAITFOR WHEN WHERE WHILE WITH WRITETEXT OUTPUT APPLY USING OFFSET""".split())
NOT_AN_ALIAS = RESERVED | {"NATURAL", "GO", "WITHIN", "OPTION", "FETCH", "FOR", "MATCHED", "TOP", "SET"}
STMT_STARTS = {"CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "EXEC", "EXECUTE", "SELECT", "DROP", "GRANT", "DENY", "REVOKE",
               "DECLARE", "SET", "IF", "BEGIN", "USE", "PRINT", "TRUNCATE", "MERGE", "RETURN", "WHILE", "RAISERROR", "THROW"}
ROUTINE_KW = {"PROC": "proc", "PROCEDURE": "proc", "FUNCTION": "func", "VIEW": "view", "TRIGGER": "trigger"}
OTHER_KW = {"SYNONYM", "SEQUENCE", "TYPE", "SCHEMA", "ROLE", "USER", "LOGIN", "ASSEMBLY", "RULE", "DEFAULT", "XML", "AGGREGATE",
            "CERTIFICATE", "FULLTEXT", "EXTERNAL", "QUEUE", "SERVICE", "CONTRACT", "PARTITION", "COLUMNSTORE"}
XML_METHODS = {"value", "query", "exist", "modify", "nodes"}
COLUMN_STOP = {"NOT", "NULL", "DEFAULT", "IDENTITY", "CONSTRAINT", "PRIMARY", "UNIQUE", "REFERENCES", "CHECK", "COLLATE",
               "ROWGUIDCOL", "SPARSE", "FILESTREAM", "MASKED", "ENCRYPTED", "GENERATED", "HIDDEN", "INDEX", "FOREIGN", "AS",
               "CLUSTERED", "NONCLUSTERED", "WITH", "ON"}
NOT_A_SOURCE = {"LOGIN", "CERTIFICATE", "ASYMMETRIC", "WINDOWS", "URL", "TAPE", "VIRTUAL_DEVICE", "EXTERNAL", "PROVIDER"}
NO_NAME_AFTER_DML = {"SET", "OF", "CASCADE", "NO", "STATISTICS", "OUTPUT", "WHEN", "AS", "FROM", "WHERE"}
_VAR = re.compile(r"\$\((\w+)\)")
MAX_DYNAMIC_DEPTH = 1


class Scanner:
    def __init__(self, path: str, text: str, variables: dict[str, str] | None = None):
        self.facts = FileFacts(path)
        self.lines = text.splitlines()
        self.vars = dict(variables or {})
        self.use_db: str | None = None
        self.batch = 0
        self._unres = False
        self._def_end: int | None = None
        self._def_owner: int | None = None
        self._def_routine = False
        self._ddl_fk_targets: list[tuple[str, ...]] = self.facts.ddl_names

    # ---- helpers
    def snip(self, line: int) -> str:
        return self.lines[line - 1].strip()[:160] if 0 < line <= len(self.lines) else ""

    def sub(self, text: str) -> str:
        def r(m):
            v = self.vars.get(m.group(1))
            if v is None:
                self._unres = True
                return m.group(0)
            return v
        return _VAR.sub(r, text) if "$(" in text else text

    def read_name(self, toks: list[Tok], i: int) -> tuple[tuple[str, ...], int, bool] | None:
        """Read `a.b.c` / `[a]..[c]` starting at i. Returns (parts, index after the name, has_unresolved_variable) or None."""
        n = len(toks)
        parts: list[str] = []
        self._unres = False
        while i < n:
            t = toks[i]
            if t.kind == "word":
                if not parts and t.text.upper() in RESERVED:
                    return None
                parts.append(t.text)
            elif t.kind in ("bracket", "dquote", "var"):
                parts.append(self.sub(t.text))
            else:
                break
            i += 1
            if i < n and toks[i].kind == "punct" and toks[i].text == "." and i + 1 < n:
                i += 1
                while i < n and toks[i].kind == "punct" and toks[i].text == ".":   # db..table: an empty schema
                    parts.append("")
                    i += 1
                continue
            break
        if not parts:
            return None
        return tuple(parts), i, self._unres

    @staticmethod
    def _local(name: str) -> bool:
        """@variable or #temp table."""
        return name[:1] in ("@", "#")

    @staticmethod
    def _up(toks: list[Tok], i: int) -> str:
        return toks[i].text.upper() if 0 <= i < len(toks) and toks[i].kind == "word" else ""

    @staticmethod
    def _is(toks: list[Tok], i: int, ch: str) -> bool:
        return 0 <= i < len(toks) and toks[i].kind == "punct" and toks[i].text == ch

    def _group_end(self, toks: list[Tok], i: int) -> int:
        """Index just after the parenthesis group that opens at toks[i] (or i+1 when it does not open one)."""
        if not self._is(toks, i, "("):
            return i + 1
        depth = 0
        for j in range(i, len(toks)):
            if toks[j].kind == "punct":
                if toks[j].text == "(":
                    depth += 1
                elif toks[j].text == ")":
                    depth -= 1
                    if depth == 0:
                        return j + 1
        return len(toks)

    def _split_commas(self, toks: list[Tok], a: int, b: int) -> list[list[Tok]]:
        items, cur, depth = [], [], 0
        for t in toks[a:b]:
            if t.kind == "punct":
                if t.text == "(":
                    depth += 1
                elif t.text == ")":
                    depth -= 1
                elif t.text == "," and depth == 0:
                    items.append(cur)
                    cur = []
                    continue
            cur.append(t)
        if cur:
            items.append(cur)
        return items

    def _add_ref(self, kind: str, parts, line: int, owner, unres: bool, dynamic: bool = False, line_override: int | None = None) -> None:
        if not parts or self._local(parts[0]) or not parts[-1]:
            return                                        # table variables, temp tables
        ln = line_override or line
        self.facts.refs.append(Ref(kind, tuple(parts), ln, self.batch, owner, self.snip(ln), dynamic, False, unres, "scan", self.use_db))

    # ---- batch
    def scan_batch(self, raw: RawBatch, index: int) -> None:
        self.batch = index
        self.scan_tokens(raw.tokens, None, False, None, raw.start_line)

    def scan_tokens(self, toks: list[Tok], owner: int | None, dynamic: bool, depth_line: int | None, start_line: int = 1) -> None:
        f = self.facts
        n = len(toks)
        ref_start = len(f.refs)
        ctes = self._ctes(toks)
        self._call_refs: list[Ref] = []
        aliases: dict[str, tuple[str, ...] | None] = {}
        paren: list[str] = []                             # for each open paren: the word before it
        in_merge = False
        table_end = -1                                    # index of the last token of the CREATE TABLE being scanned
        table_owner: int | None = None
        i = 0
        if n and toks[0].kind == "word" and toks[0].text.upper() == "USE":
            r = self.read_name(toks, 1)
            if r and len(r[0]) == 1 and not r[2]:
                self.use_db = r[0][0]
                if r[0][0] not in f.use_databases:
                    f.use_databases.append(r[0][0])
                i = r[1]                                          # the rest of the batch is scanned in the new database

        def cur_owner() -> int | None:
            return table_owner if i <= table_end else owner

        while i < n:
            t = toks[i]
            k = t.kind
            if k == "punct":
                if t.text == "(":
                    paren.append(self._up(toks, i - 1))
                elif t.text == ")":
                    if paren:
                        paren.pop()
                elif t.text == ";":
                    in_merge = False
                i += 1
                continue
            if i > table_end >= 0:
                table_end = -1
            if k != "word":
                if k in ("bracket", "dquote", "var") and not self._is(toks, i - 1, "."):
                    i = self._maybe_call(toks, i, cur_owner(), dynamic, depth_line, ctes, aliases)
                else:
                    i += 1
                continue
            u = t.text.upper()
            prev = self._up(toks, i - 1)
            if u in ("CREATE", "ALTER"):
                before = len(f.definitions)
                j = self._definition(toks, i, dynamic, depth_line)
                for d_ in f.definitions[before:]:
                    d_.use_db = self.use_db
                if j > i:
                    if self._def_end is not None:                      # a CREATE TABLE: its own refs belong to the table
                        table_owner, table_end = self._def_owner, self._def_end
                    if self._def_routine:
                        owner = self._def_owner
                    i = j
                    continue
            elif u == "FROM":
                if not (self._is_fetch(toks, i) or (paren and paren[-1] == "TRIM")):
                    i = self._sources(toks, i + 1, cur_owner(), dynamic, depth_line, aliases, True)
                    continue
            elif u in ("JOIN", "APPLY"):
                i = self._sources(toks, i + 1, cur_owner(), dynamic, depth_line, aliases, False)
                continue
            elif u == "INSERT" and prev not in ("ON", "FOR", "AFTER", "OF", "BEFORE", ","):
                j = i + 1
                if self._up(toks, j) == "TOP":
                    j = self._group_end(toks, j + 1)
                if self._up(toks, j) == "INTO":
                    j += 1
                r = self.read_name(toks, j)
                if r:
                    self._add_ref("write", r[0], toks[j].line, cur_owner(), r[2], dynamic, depth_line)
                    i = r[1]
                    continue
            elif u in ("UPDATE", "DELETE") and prev not in ("ON", "FOR", "AFTER", "OF", "BEFORE", ",", "OR"):
                j = i + 1
                if self._up(toks, j) == "TOP":
                    j = self._group_end(toks, j + 1)
                if u == "UPDATE" and self._up(toks, j) == "STATISTICS":
                    r = self.read_name(toks, j + 1)
                    i = r[1] if r else j + 1
                    continue
                if u == "DELETE" and self._up(toks, j) == "FROM":
                    j += 1
                    r = self.read_name(toks, j)
                    if r:
                        self._add_ref("write", r[0], toks[j].line, cur_owner(), r[2], dynamic, depth_line)
                        i = self._after_source(toks, r[1], aliases, r[0])
                        continue
                elif self._up(toks, j) not in NO_NAME_AFTER_DML:
                    r = self.read_name(toks, j)
                    if r and not self._is(toks, r[1], "("):
                        self._add_ref("write", r[0], toks[j].line, cur_owner(), r[2], dynamic, depth_line)
                        i = r[1]
                        continue
            elif u == "MERGE":
                j = i + 1
                if self._up(toks, j) == "TOP":
                    j = self._group_end(toks, j + 1)
                if self._up(toks, j) == "INTO":
                    j += 1
                r = self.read_name(toks, j)
                if r:
                    in_merge = True
                    self._add_ref("write", r[0], toks[j].line, cur_owner(), r[2], dynamic, depth_line)
                    i = self._after_source(toks, r[1], aliases, r[0])
                    continue
            elif u == "USING" and in_merge:
                in_merge = False
                if not self._is(toks, i + 1, "("):
                    i = self._sources(toks, i + 1, cur_owner(), dynamic, depth_line, aliases, False)
                    continue
            elif u == "TRUNCATE" and self._up(toks, i + 1) == "TABLE":
                r = self.read_name(toks, i + 2)
                if r:
                    self._add_ref("write", r[0], toks[i + 2].line, cur_owner(), r[2], dynamic, depth_line)
                    i = r[1]
                    continue
            elif u == "INTO" and prev not in ("INSERT", "MERGE"):
                r = self.read_name(toks, i + 1)
                if r:
                    self._add_ref("write", r[0], toks[i + 1].line, cur_owner(), r[2], dynamic, depth_line)
                    i = r[1]
                    continue
            elif u == "IDENTITY_INSERT":
                r = self.read_name(toks, i + 1)
                if r:
                    self._add_ref("write", r[0], toks[i + 1].line, cur_owner(), r[2], dynamic, depth_line)
                    i = r[1]
                    continue
            elif u in ("EXEC", "EXECUTE") and prev != "WITH":
                i = self._exec(toks, i, cur_owner(), dynamic, depth_line)
                continue
            elif u == "NEXT" and self._up(toks, i + 1) == "VALUE" and self._up(toks, i + 2) == "FOR":
                r = self.read_name(toks, i + 3)
                if r:
                    self._add_ref("seq", r[0], toks[i + 3].line, cur_owner(), r[2], dynamic, depth_line)
                    i = r[1]
                    continue
            elif u == "REFERENCES":
                r = self.read_name(toks, i + 1)                         # foreign keys are read by the DDL parser
                i = r[1] if r else i + 1
                continue
            elif u == "AS" and i + 1 < n and toks[i + 1].kind in ("word", "bracket", "dquote") and not self._is(toks, i + 1, "("):
                a = toks[i + 1].text
                if toks[i + 1].kind != "word" or a.upper() not in NOT_AN_ALIAS:
                    aliases.setdefault(a.casefold(), None)
            elif u not in RESERVED and not self._is(toks, i - 1, "."):
                i = self._maybe_call(toks, i, cur_owner(), dynamic, depth_line, ctes, aliases)
                continue
            i += 1

        # one-part names that are aliases or CTE names are probably not tables; `UPDATE o ... FROM dbo.Orders o` writes dbo.Orders
        extra: list[Ref] = []
        for r in f.refs[ref_start:]:
            if len(r.parts) == 1 and (r.parts[0].casefold() in aliases or r.parts[0].casefold() in ctes):
                r.maybe_alias = True
                target = aliases.get(r.parts[0].casefold())
                if r.kind == "write" and target:
                    extra.append(Ref("write", target, r.line, r.batch, r.owner, r.snippet, r.dynamic, False, r.unresolved_var, "scan", r.use_db))
        f.refs.extend(extra)
        drop = {id(r) for r in self._call_refs if r.parts[0].casefold() in aliases}
        if drop:
            f.refs[ref_start:] = [r for r in f.refs[ref_start:] if id(r) not in drop]

    # ---- references
    def _is_fetch(self, toks: list[Tok], i: int) -> bool:
        return any(self._up(toks, i - k) == "FETCH" for k in (1, 2, 3))          # FETCH [NEXT|PRIOR|ABSOLUTE n|...] FROM cursor

    def _ctes(self, toks: list[Tok]) -> set[str]:
        out: set[str] = set()
        for i, t in enumerate(toks):
            if t.kind in ("word", "bracket", "dquote") and (i == 0 or self._up(toks, i - 1) == "WITH" or self._is(toks, i - 1, ",")):
                j = i + 1
                if self._is(toks, j, "("):
                    j = self._group_end(toks, j)
                if self._up(toks, j) == "AS" and self._is(toks, j + 1, "(") and (t.kind != "word" or t.text.upper() not in RESERVED):
                    out.add(t.text.casefold())
        return out

    def _after_source(self, toks: list[Tok], j: int, aliases: dict, parts: tuple[str, ...] | None = None) -> int:
        """Skip an optional alias (`AS x` / `x`) and table hints after a table name; record the alias."""
        if self._up(toks, j) == "AS" and j + 1 < len(toks) and toks[j + 1].kind in ("word", "bracket", "dquote"):
            aliases[toks[j + 1].text.casefold()] = parts
            j += 2
        elif j < len(toks) and toks[j].kind in ("word", "bracket", "dquote") and (toks[j].kind != "word" or toks[j].text.upper() not in NOT_AN_ALIAS):
            aliases[toks[j].text.casefold()] = parts
            j += 1
        if self._up(toks, j) == "WITH" and self._is(toks, j + 1, "("):
            j = self._group_end(toks, j + 1)
        elif self._is(toks, j, "(") and self._up(toks, j + 1) in ("NOLOCK", "READUNCOMMITTED", "HOLDLOCK", "UPDLOCK", "ROWLOCK", "TABLOCK", "READPAST"):
            j = self._group_end(toks, j)
        return j

    def _sources(self, toks, j, owner, dynamic, line, aliases, comma_list: bool) -> int:
        """Table sources after FROM / JOIN / APPLY / USING: names, table-valued function calls; skips subqueries and builtins."""
        while True:
            r = self.read_name(toks, j)
            if r is None or self._local(r[0][0]):
                if r is not None:                                       # @tablevar / #temp: still skip its alias
                    j = self._after_source(toks, r[1], aliases)
                    if comma_list and self._is(toks, j, ",") and j + 1 < len(toks):
                        j += 1
                        continue
                return j
            parts, e, unres = r
            if self._is(toks, e, "=") or (len(parts) == 1 and parts[0].upper() in NOT_A_SOURCE):
                return j                                                # FROM DISK = '...' / CREATE USER u FROM LOGIN l
            if self._is(toks, e, "("):                                  # a function: table-valued when schema-qualified
                if len(parts) >= 2:
                    self._add_ref("read", parts, toks[j].line, owner, unres, dynamic, line)
                return e                                                # arguments are scanned by the caller's loop
            self._add_ref("read", parts, toks[j].line, owner, unres, dynamic, line)
            j = self._after_source(toks, e, aliases, parts)
            if comma_list and self._is(toks, j, ",") and j + 1 < len(toks) and toks[j + 1].kind in ("word", "bracket", "dquote", "var"):
                j += 1
                continue
            return j

    def _maybe_call(self, toks, i, owner, dynamic, line, ctes, aliases) -> int:
        """A schema-qualified name followed by `(` outside any FROM/INSERT context is a function call."""
        r = self.read_name(toks, i)
        if r is None:
            return i + 1
        parts, e, unres = r
        if len(parts) >= 2 and self._is(toks, e, "(") and parts[-1].casefold() not in XML_METHODS \
                and parts[0].casefold() not in aliases and parts[0].casefold() not in ctes and not self._local(parts[0]):
            prev = self._up(toks, i - 1)
            if prev not in ("REFERENCES", "TABLE", "INTO", "INSERT", "UPDATE", "VIEW", "PROC", "PROCEDURE", "FUNCTION", "TRIGGER",
                            "INDEX", "TYPE", "SYNONYM", "SEQUENCE", "TRUNCATE", "MERGE", "CONSTRAINT"):
                n0 = len(self.facts.refs)
                self._add_ref("exec", parts, toks[i].line, owner, unres, dynamic, line)
                if len(self.facts.refs) > n0:
                    self._call_refs.append(self.facts.refs[-1])
        return e

    def _exec(self, toks, i, owner, dynamic, line) -> int:
        f = self.facts
        j = i + 1
        if self._up(toks, j) == "AS":                                    # EXECUTE AS USER = ... / WITH EXECUTE AS OWNER
            return j + 1
        if self._is(toks, j, "("):                                       # EXEC ('...') / EXEC (@sql)
            f.dynamic_sites += 1
            lit = j + 1 < len(toks) and toks[j + 1].kind == "string" and self._is(toks, j + 2, ")")
            self._dynamic_literal(toks[j + 1].text if lit else None, owner, dynamic, toks[i].line, line)
            return j + 1
        if j < len(toks) and toks[j].kind == "word" and toks[j].text.startswith("@"):
            if self._is(toks, j + 1, "="):                               # EXEC @rc = proc
                j += 2
            else:                                                        # EXEC @procname: dynamic
                f.dynamic_sites += 1
                return j + 1
        r = self.read_name(toks, j)
        if r is None:
            return j
        parts, e, unres = r
        if parts[-1].casefold() == "sp_executesql" and len(parts) <= 2:
            f.dynamic_sites += 1
            lit = e < len(toks) and toks[e].kind == "string"
            self._dynamic_literal(toks[e].text if lit else None, owner, dynamic, toks[i].line, line)
            return e
        self._add_ref("exec", parts, toks[j].line, owner, unres, dynamic, line)
        return e

    def _dynamic_literal(self, text: str | None, owner, dynamic, at_line: int, line_override) -> None:
        if owner is not None:
            p = self.facts.definitions[owner].props
            p["dynamic_sql"] = p.get("dynamic_sql", 0) + 1
        if text is None or dynamic:
            return
        self.facts.dynamic_literal_sites += 1
        sub, _ = tokenize(text)
        self.scan_tokens(sub, owner, True, at_line)

    # ---- definitions
    def _definition(self, toks: list[Tok], i: int, dynamic: bool, line) -> int:
        """Handle CREATE/ALTER at toks[i]. Returns the index to continue from (> i when it was a definition) and sets
        self._def_* for the caller."""
        self._def_end, self._def_owner, self._def_routine = None, None, False
        f = self.facts
        j = i + 1
        is_alter = toks[i].text.upper() == "ALTER"
        if self._up(toks, j) == "OR" and self._up(toks, j + 1) == "ALTER":
            j += 2
        kw = self._up(toks, j)
        while kw in ("UNIQUE", "CLUSTERED", "NONCLUSTERED", "COLUMNSTORE", "FULLTEXT", "SPATIAL", "XML", "PRIMARY", "SELECTIVE", "EXTERNAL") \
                and not (kw == "EXTERNAL" and self._up(toks, j + 1) in ("TABLE",)):
            j += 1
            kw = self._up(toks, j)
        if kw == "INDEX" or kw == "STATISTICS":
            k = j + 1
            while k < len(toks) and self._up(toks, k) != "ON" and not (toks[k].kind == "word" and toks[k].text.upper() in STMT_STARTS):
                k += 1
            if self._up(toks, k) == "ON":
                r = self.read_name(toks, k + 1)
                if r:
                    f.ddl_names.append(r[0])
                return r[1] if r else k + 1
            return j + 1
        external = False
        if kw == "EXTERNAL" and self._up(toks, j + 1) == "TABLE" and not is_alter:
            j, kw, external = j + 1, "TABLE", True
        if kw == "TABLE" and is_alter:
            return self._alter_table(toks, j)
        if kw in ROUTINE_KW:
            kind = ROUTINE_KW[kw]
            r = self.read_name(toks, j + 1)
            if r is None or self._local(r[0][0]):
                return i
            parts, e, _ = r
            d = Definition(kind, parts, toks[j + 1].line, self.batch)
            f.definitions.append(d)
            idx = len(f.definitions) - 1
            self._def_owner, self._def_routine = idx, True
            if kind == "trigger":
                if self._up(toks, e) == "ON":
                    t = self.read_name(toks, e + 1)
                    if t and t[0][0].upper() not in ("DATABASE", "ALL"):
                        d.trigger_table = t[0]
                        f.ddl_names.append(t[0])
                        e = t[1]
            elif kind in ("proc", "func"):
                a = e
                if self._is(toks, a, "("):
                    b = self._group_end(toks, a)
                    d.props["parameters"] = self._params(toks, a + 1, b - 1)
                    a = b
                elif kind == "proc":
                    b = a
                    while b < len(toks) and self._up(toks, b) not in ("AS", "WITH", "FOR"):
                        b += 1
                    if b > a:
                        d.props["parameters"] = self._params(toks, a, b)
                    a = b
                if kind == "func":
                    k = a
                    if self._up(toks, k) == "RETURNS":
                        if self._up(toks, k + 1) == "TABLE":
                            d.props["function_kind"] = "inline_table"
                        elif k + 2 < len(toks) and toks[k + 1].text.startswith("@") and self._up(toks, k + 2) == "TABLE":
                            d.props["function_kind"] = "multi_statement_table"
                        else:
                            d.props["function_kind"] = "scalar"
            return e
        if kw == "TABLE":
            r = self.read_name(toks, j + 1)
            if r is None or self._local(r[0][0]):
                return i
            parts, e, _ = r
            d = Definition("table", parts, toks[j + 1].line, self.batch)
            if external:
                d.props["external"] = True
            f.definitions.append(d)
            idx = len(f.definitions) - 1
            if self._up(toks, e) == "AS" and self._up(toks, e + 1) in ("FILETABLE", "NODE", "EDGE"):
                d.props["table_kind"] = toks[e + 1].text.lower()
            if self._is(toks, e, "("):
                end = self._group_end(toks, e)
                self._columns(toks, e + 1, end - 1, d)
                tail_end = self._table_options(toks, end, d)
                self._def_end, self._def_owner = tail_end - 1, idx
                return e
            return e
        if kw in OTHER_KW and not is_alter:
            k = j + 1
            if kw in ("PRIMARY", "SELECTIVE"):
                return i
            if kw == "PARTITION" and self._up(toks, k) in ("FUNCTION", "SCHEME"):
                k += 1
            r = self.read_name(toks, k)
            if r is None or self._local(r[0][0]):
                return i
            parts, e, _ = r
            d = Definition("other", parts, toks[k].line, self.batch, other=kw.lower())
            if kw == "SYNONYM" and self._up(toks, e) == "FOR":
                t = self.read_name(toks, e + 1)
                if t:
                    d.synonym_for = t[0]
                    self.facts.ddl_names.append(t[0])
                    e = t[1]
            f.definitions.append(d)
            return e
        return i

    def _params(self, toks: list[Tok], a: int, b: int) -> list[str]:
        out = []
        for item in self._split_commas(toks, a, b):
            if item and item[0].text.startswith("@"):
                k = len(item)
                for m, t in enumerate(item[1:], 1):
                    if (t.kind == "punct" and t.text == "=") or (t.kind == "word" and t.text.upper() in ("OUTPUT", "OUT", "READONLY", "VARYING")):
                        k = m
                        break
                typ = self._type_text([t for t in item[1:k] if not (t.kind == "word" and t.text.upper() == "AS")])
                out.append(f"{item[0].text} {typ}".strip())
        return out[:200]

    def _type_text(self, toks: list[Tok]) -> str:
        out = []
        for t in toks:
            out.append(t.text)
        s = ""
        for x in out:
            s += x if x in ("(", ")", ",", ".") or s.endswith(("(", ".")) else (" " + x if s else x)
        return s.replace(" (", "(").replace(", ", ",").strip()

    def _columns(self, toks: list[Tok], a: int, b: int, d: Definition) -> None:
        for item in self._split_commas(toks, a, b):
            if not item:
                continue
            first = item[0].text.upper() if item[0].kind == "word" else ""
            if first in ("CONSTRAINT", "PRIMARY", "UNIQUE", "FOREIGN", "CHECK", "INDEX", "PERIOD"):
                self._table_constraint(item, d)
                continue
            if item[0].kind not in ("word", "bracket", "dquote") or first in RESERVED - {"KEY"}:
                continue
            col = Column(item[0].text)
            rest = item[1:]
            if rest and rest[0].kind == "word" and rest[0].text.upper() == "AS":
                col.computed = True
            else:
                k, depth = len(rest), 0
                for m, t in enumerate(rest):
                    if t.kind == "punct" and t.text == "(":
                        depth += 1
                    elif t.kind == "punct" and t.text == ")":
                        depth -= 1
                    elif depth == 0 and t.kind == "word" and t.text.upper() in COLUMN_STOP:
                        k = m
                        break
                col.data_type = self._type_text(rest[:k]) or None
            for m in range(len(rest)):
                u = rest[m].text.upper() if rest[m].kind == "word" else ""
                if u == "NOT" and m + 1 < len(rest) and rest[m + 1].text.upper() == "NULL":
                    col.nullable = False
                elif u == "NULL" and (m == 0 or rest[m - 1].text.upper() != "NOT"):
                    col.nullable = True if col.nullable is None else col.nullable
                elif u == "IDENTITY":
                    col.identity = True
                elif u == "PRIMARY" and m + 1 < len(rest) and rest[m + 1].text.upper() == "KEY":
                    col.primary_key = True
                elif u == "REFERENCES":
                    r = self.read_name(rest, m + 1)
                    if r:
                        refcols: list[str] = []
                        if self._is(rest, r[1], "("):
                            refcols = [x[0].text for x in self._split_commas(rest, r[1] + 1, self._group_end(rest, r[1]) - 1) if x]
                        d.foreign_keys.append(ForeignKey([col.name], r[0], refcols, rest[m].line))
                        self._ddl_fk_targets.append(r[0])
            d.columns.append(col)

    def _table_constraint(self, item: list[Tok], d: Definition) -> None:
        name = None
        k = 0
        if item[0].text.upper() == "CONSTRAINT" and len(item) > 1:
            name, k = item[1].text, 2
        kw = item[k].text.upper() if k < len(item) and item[k].kind == "word" else ""
        if kw == "PRIMARY":
            if k + 2 < len(item) and self._is(item, k + 3 if item[k + 2].text.upper() in ("CLUSTERED", "NONCLUSTERED") else k + 2, "("):
                s = k + 3 if item[k + 2].text.upper() in ("CLUSTERED", "NONCLUSTERED") else k + 2
                cols = {x[0].text.casefold() for x in self._split_commas(item, s + 1, self._group_end(item, s) - 1) if x}
                for c in d.columns:
                    if c.name.casefold() in cols:
                        c.primary_key = True
        elif kw == "FOREIGN":
            s = k + 2
            if self._is(item, s, "("):
                e = self._group_end(item, s)
                cols = [x[0].text for x in self._split_commas(item, s + 1, e - 1) if x]
                if e < len(item) and item[e].text.upper() == "REFERENCES":
                    r = self.read_name(item, e + 1)
                    if r:
                        refcols = []
                        if self._is(item, r[1], "("):
                            refcols = [x[0].text for x in self._split_commas(item, r[1] + 1, self._group_end(item, r[1]) - 1) if x]
                        d.foreign_keys.append(ForeignKey(cols, r[0], refcols, item[0].line, name))
                        self._ddl_fk_targets.append(r[0])

    def _table_options(self, toks: list[Tok], i: int, d: Definition) -> int:
        """Options after the column list (ON filegroup, WITH (...)): system-versioning history table, memory optimised."""
        j = i
        while j < len(toks):
            t = toks[j]
            if t.kind == "word":
                u = t.text.upper()
                if u in STMT_STARTS and u not in ("SET",):
                    break
                if u == "HISTORY_TABLE" and self._is(toks, j + 1, "="):
                    r = self.read_name(toks, j + 2)
                    if r:
                        d.history_table = r[0]
                        self.facts.ddl_names.append(r[0])
                        j = r[1]
                        continue
                if u == "MEMORY_OPTIMIZED" and self._is(toks, j + 1, "=") and self._up(toks, j + 2) == "ON":
                    d.props["memory_optimized"] = True
                if u == "SYSTEM_VERSIONING" and self._is(toks, j + 1, "=") and self._up(toks, j + 2) == "ON":
                    d.props["system_versioned"] = True
            elif t.kind == "punct" and t.text == ";":
                break
            j += 1
        return j

    def _alter_table(self, toks: list[Tok], j: int) -> int:
        """`ALTER TABLE t ... ADD [CONSTRAINT n] FOREIGN KEY (a) REFERENCES u (b)`: foreign keys added after creation."""
        r = self.read_name(toks, j + 1)
        if r is None:
            return j + 1
        table, e, _ = r
        self.facts.ddl_names.append(table)
        k = e
        while k < len(toks):
            u = self._up(toks, k)
            if (u in STMT_STARTS and u not in ("SET",)) or self._is(toks, k, ";"):
                break
            if u == "FOREIGN" and self._up(toks, k + 1) == "KEY" and self._is(toks, k + 2, "("):
                end = self._group_end(toks, k + 2)
                cols = [x[0].text for x in self._split_commas(toks, k + 3, end - 1) if x]
                if self._up(toks, end) == "REFERENCES":
                    t = self.read_name(toks, end + 1)
                    if t:
                        refcols = []
                        if self._is(toks, t[1], "("):
                            refcols = [x[0].text for x in self._split_commas(toks, t[1] + 1, self._group_end(toks, t[1]) - 1) if x]
                        name = toks[k - 1].text if k >= 2 and self._up(toks, k - 2) == "CONSTRAINT" else None
                        self.facts.alter_foreign_keys.append((table, ForeignKey(cols, t[0], refcols, toks[k].line, name)))
                        self.facts.ddl_names.append(t[0])
                        k = t[1]
                        continue
            k += 1
        return e


def _dedupe(refs: list[Ref]) -> list[Ref]:
    """One reference per (kind, name, owner, batch, flags): the first occurrence. A data-seeding script that inserts into the same
    table 30,000 times would otherwise carry 30,000 identical references (edges are deduplicated later anyway)."""
    seen: set[tuple] = set()
    out = []
    for r in refs:
        key = (r.kind, tuple(p.casefold() for p in r.parts), r.owner, r.batch, r.dynamic, r.maybe_alias, r.unresolved_var, r.use_db)
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def scan_script(path: str, text: str, script, variables: dict[str, str]) -> FileFacts:
    """Scan every batch of an already split script into FileFacts (no sqlfluff)."""
    s = Scanner(path, text, {**variables, **script.variables})
    for idx, b in enumerate(script.batches):
        s.scan_batch(b, idx)
    s.facts.refs = _dedupe(s.facts.refs)
    s.facts.variables = dict(script.variables)
    s.facts.includes = list(script.includes)
    s.facts.clean_lex = script.clean
    s.facts.tokens = script.tokens
    return s.facts
