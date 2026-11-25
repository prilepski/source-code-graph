"""T-SQL lexer, batch splitter and token scanner: definitions, columns, foreign keys and references."""
from __future__ import annotations

import pytest

from legacy_graph.adapters.tsql.lexer import tokenize
from legacy_graph.adapters.tsql.preprocess import split_script
from legacy_graph.adapters.tsql.scanner import scan_script


def scan(sql: str, variables: dict | None = None):
    return scan_script("f.sql", sql, split_script(sql), variables or {})


def refs(sql: str, variables=None, alias=False):
    """Sorted (kind, dotted name) of the references, without names that are probably aliases or CTEs."""
    f = scan(sql, variables)
    return sorted((r.kind, ".".join(r.parts)) for r in f.refs if alias or not r.maybe_alias)


# ---------------- lexer ----------------
def test_comments_and_strings_are_single_tokens():
    toks, clean = tokenize("SELECT 'a -- b', /* x /* nested */ y */ c -- tail\nFROM [t]]x]")
    assert clean
    assert [(t.kind, t.text) for t in toks] == [("word", "SELECT"), ("string", "a -- b"), ("punct", ","), ("word", "c"), ("word", "FROM"), ("bracket", "t]x")]
    assert [t.line for t in toks] == [1, 1, 1, 1, 2, 2]


@pytest.mark.parametrize("sql", ["select /* open", "select 'open", "select * from t /* a /* b */"])
def test_unterminated_comment_or_string_is_reported(sql):
    assert tokenize(sql)[1] is False


def test_tokens_know_their_line_and_whether_they_start_it():
    toks, _ = tokenize("a b\n  c\n/* x */ d")
    assert [(t.text, t.line, t.bol) for t in toks] == [("a", 1, True), ("b", 1, False), ("c", 2, True), ("d", 3, True)]


def test_variables_temp_tables_and_directives():
    toks, _ = tokenize("SELECT $(Db), #t, ##g, @@ROWCOUNT, @v, $action\n:setvar Db master\n   :r .\\x.sql")
    assert [t.kind for t in toks if t.kind in ("var", "cmd")] == ["var", "cmd", "cmd"]
    assert {t.text for t in toks if t.kind == "word"} >= {"#t", "##g", "@@ROWCOUNT", "@v", "$action"}


# ---------------- batches and SQLCMD ----------------
def test_go_splits_batches_but_not_inside_strings_or_comments_or_lines_with_code():
    s = split_script("SELECT 'GO'\n/*\nGO\n*/\nSELECT 1 GO\nGO\nSELECT 2\nGO 5\nSELECT 3")
    # `SELECT 1 GO` is not a separator (GO must be alone on its line); the GO inside the string and the comment are not either
    assert [[t.text for t in b.tokens] for b in s.batches] == [["SELECT", "GO", "SELECT", "1", "GO"], ["SELECT", "2"], ["SELECT", "3"]]
    assert [b.start_line for b in s.batches] == [1, 7, 9]


def test_sqlcmd_setvar_and_include_are_extracted():
    s = split_script(':setvar DatabaseName "WWI"\n:setvar Plain value\n:r .\\seed\\a.sql\n:R "b c.sql"\nSELECT 1')
    assert s.variables == {"DatabaseName": "WWI", "Plain": "value"}
    assert s.includes == [(".\\seed\\a.sql", 3), ("b c.sql", 4)]
    assert len(s.batches) == 1


# ---------------- references ----------------
@pytest.mark.parametrize("sql,expected", [
    ("SELECT * FROM dbo.A a INNER JOIN [dbo].[B] b ON b.i=a.i LEFT OUTER JOIN C ON C.i=a.i", [("read", "dbo.A"), ("read", "dbo.B"), ("read", "C")]),
    ("SELECT * FROM dbo.A a, dbo.B b WHERE a.i=b.i", [("read", "dbo.A"), ("read", "dbo.B")]),
    ("SELECT * FROM dbo.A WITH (NOLOCK) JOIN dbo.B (NOLOCK) ON 1=1", [("read", "dbo.A"), ("read", "dbo.B")]),
    ("SELECT * FROM (SELECT x FROM dbo.Inner1) d JOIN dbo.O o ON 1=1", [("read", "dbo.Inner1"), ("read", "dbo.O")]),
    ("SELECT * FROM (VALUES (1),(2)) AS v(a) CROSS JOIN dbo.T", [("read", "dbo.T")]),
    ("WITH x AS (SELECT * FROM dbo.A), y(c) AS (SELECT 1) SELECT * FROM x JOIN y ON 1=1", [("read", "dbo.A")]),
    ("SELECT * FROM STRING_SPLIT(@a, ','), OPENJSON(@j) j", []),
    ("SELECT * FROM dbo.fn_Items(1) i CROSS APPLY dbo.fn_Price(i.id) p CROSS APPLY OPENJSON(@x)", [("read", "dbo.fn_Items"), ("read", "dbo.fn_Price")]),
    ("SELECT * FROM #tmp t JOIN @tv v ON 1=1 JOIN dbo.Real r ON 1=1", [("read", "dbo.Real")]),
    ("SELECT * FROM OtherDb.dbo.T, [a].[b]..[c], Srv.Db.dbo.Remote", [("read", "OtherDb.dbo.T"), ("read", "a.b..c"), ("read", "Srv.Db.dbo.Remote")]),
    ("SELECT TRIM('x' FROM col) FROM dbo.T", [("read", "dbo.T")]),
    ("FETCH NEXT FROM cur INTO @a; FETCH FROM cur2 INTO @b", []),
    ("SELECT * FROM T WHERE x IN (SELECT y FROM U)", [("read", "T"), ("read", "U")]),
])
def test_read_references(sql, expected):
    assert [r for r in refs(sql) if r[0] == "read"] == sorted(expected)


@pytest.mark.parametrize("sql,expected", [
    ("INSERT INTO dbo.T (a, b) VALUES (1, 2)", [("write", "dbo.T")]),
    ("INSERT dbo.T SELECT * FROM dbo.S", [("read", "dbo.S"), ("write", "dbo.T")]),
    ("INSERT TOP (5) INTO dbo.T SELECT 1", [("write", "dbo.T")]),
    ("INSERT INTO #t SELECT 1; INSERT INTO @tv VALUES (1)", []),
    ("UPDATE dbo.T SET a = 1 WHERE b = 2", [("write", "dbo.T")]),
    ("UPDATE TOP (5) dbo.T SET a = 1", [("write", "dbo.T")]),
    ("UPDATE o SET o.x = 1 FROM dbo.Orders o JOIN dbo.L l ON l.id = o.id", [("read", "dbo.L"), ("read", "dbo.Orders"), ("write", "dbo.Orders")]),
    ("UPDATE STATISTICS dbo.T (ix)", []),
    ("DELETE FROM dbo.T WHERE a = 1", [("write", "dbo.T")]),
    ("DELETE dbo.T", [("write", "dbo.T")]),
    ("DELETE TOP (1) FROM dbo.T", [("write", "dbo.T")]),
    ("DELETE c FROM dbo.Customers c JOIN dbo.O o ON 1=1", [("read", "dbo.Customers"), ("read", "dbo.O"), ("write", "dbo.Customers")]),
    ("TRUNCATE TABLE dbo.T", [("write", "dbo.T")]),
    ("SELECT a INTO dbo.Copy FROM dbo.Src", [("read", "dbo.Src"), ("write", "dbo.Copy")]),
    ("SELECT a INTO #t FROM dbo.Src", [("read", "dbo.Src")]),
    ("SET IDENTITY_INSERT dbo.T ON", [("write", "dbo.T")]),
    ("BULK INSERT dbo.T FROM 'c:\\x.csv'", [("write", "dbo.T")]),
    ("MERGE dbo.Inv AS t USING (SELECT * FROM dbo.Stg) AS s ON t.i = s.i WHEN MATCHED THEN UPDATE SET q = s.q "
     "WHEN NOT MATCHED THEN INSERT (i) VALUES (s.i) WHEN NOT MATCHED BY SOURCE THEN DELETE OUTPUT $action INTO dbo.Log (a);",
     [("read", "dbo.Stg"), ("write", "dbo.Inv"), ("write", "dbo.Log")]),
    ("MERGE INTO dbo.Inv t USING dbo.Stg s ON t.i = s.i WHEN MATCHED THEN UPDATE SET q = 1;", [("read", "dbo.Stg"), ("write", "dbo.Inv")]),
])
def test_write_references(sql, expected):
    assert refs(sql) == sorted(expected)


@pytest.mark.parametrize("sql", [
    "CREATE TRIGGER t ON dbo.X AFTER INSERT, UPDATE, DELETE AS SELECT 1",
    "CREATE TRIGGER t ON dbo.X FOR UPDATE AS SELECT 1",
    "CREATE TRIGGER t ON dbo.X INSTEAD OF DELETE AS SELECT 1",
    "CREATE TABLE dbo.C (a INT REFERENCES dbo.P (a) ON DELETE CASCADE ON UPDATE NO ACTION)",
    "CREATE TABLE dbo.C (a INT, FOREIGN KEY (a) REFERENCES dbo.P (a) ON DELETE SET NULL)",
    "DECLARE c CURSOR FOR SELECT 1 FOR UPDATE OF a",
])
def test_event_keywords_are_not_dml(sql):
    assert not [r for r in refs(sql) if r[0] == "write"]


@pytest.mark.parametrize("sql,expected", [
    ("EXEC dbo.p", [("exec", "dbo.p")]),
    ("EXECUTE [dbo].[p] @a = 1, @b = 2", [("exec", "dbo.p")]),
    ("EXEC @rc = dbo.p @x", [("exec", "dbo.p")]),
    ("EXEC usp_x", [("exec", "usp_x")]),
    ("INSERT INTO dbo.T EXEC dbo.p", [("exec", "dbo.p"), ("write", "dbo.T")]),
    ("CREATE PROC x WITH EXECUTE AS OWNER AS SELECT 1", []),
    ("EXECUTE AS USER = 'u'; REVERT", []),
    ("EXEC (@sql)", []),
    ("EXEC @procname", []),
    ("SELECT dbo.fn(1), [dbo].[fn2](a), db.dbo.fn3(1)", [("exec", "db.dbo.fn3"), ("exec", "dbo.fn"), ("exec", "dbo.fn2")]),
    ("SELECT OBJECT_ID('x'), SCOPE_IDENTITY(), COUNT(*) FROM dbo.T", [("read", "dbo.T")]),
    ("SELECT x.value('(@id)[1]', 'int'), t.c.query('.'), y.nodes('/a') FROM dbo.T x", [("read", "dbo.T")]),
    ("SELECT sp.Border.STAsText() FROM dbo.Places sp", [("read", "dbo.Places")]),
    ("SELECT NEXT VALUE FOR dbo.seq", [("seq", "dbo.seq")]),
])
def test_exec_and_function_references(sql, expected):
    assert [r for r in refs(sql) if r[0] in ("exec", "seq") or r in expected] == sorted(expected)


def test_nothing_inside_comments_or_strings_is_a_reference():
    assert refs("SELECT 'FROM dbo.A', 1 -- FROM dbo.B\n/* JOIN dbo.C */ FROM dbo.D") == [("read", "dbo.D")]
    assert refs("PRINT 'EXEC dbo.p; INSERT INTO dbo.T'") == []


# ---------------- dynamic SQL ----------------
def test_dynamic_sql_literals_are_scanned_and_flagged():
    f = scan("CREATE PROC p AS BEGIN EXEC sp_executesql N'SELECT * FROM dbo.Dyn'; EXEC('INSERT INTO dbo.Log VALUES (1)'); "
             "EXEC (@sql); EXEC sp_executesql @stmt; END")
    assert f.dynamic_sites == 4 and f.dynamic_literal_sites == 2
    assert sorted((r.kind, ".".join(r.parts), r.dynamic) for r in f.refs) == [("read", "dbo.Dyn", True), ("write", "dbo.Log", True)]
    assert f.definitions[0].props["dynamic_sql"] == 4


def test_dynamic_sql_inside_dynamic_sql_is_not_followed():
    f = scan("EXEC('EXEC(''SELECT * FROM dbo.Deep'')')")
    assert f.dynamic_sites == 2 and f.dynamic_literal_sites == 1 and f.refs == []


# ---------------- SQLCMD variables and USE ----------------
def test_sqlcmd_variables_are_substituted_in_names():
    sql = "SELECT * FROM [$(Db)].dbo.T JOIN $(Db2).dbo.U ON 1=1"
    assert refs(sql, {"Db": "WWI", "Db2": "Other"}) == [("read", "Other.dbo.U"), ("read", "WWI.dbo.T")]
    f = scan(sql, {"Db": "WWI"})
    assert [r.unresolved_var for r in f.refs] == [False, True]


def test_setvar_in_the_file_wins_over_nothing_and_use_sets_the_database():
    f = scan(":setvar Db X\nUSE [$(Db)]\nGO\nSELECT * FROM dbo.T")
    assert f.use_databases == ["X"] and f.refs[0].use_db == "X"


# ---------------- definitions ----------------
def test_procedure_definition_with_parameters():
    f = scan("CREATE OR ALTER PROCEDURE [Sales].[usp_Get] @id INT, @name NVARCHAR(50) = N'x', @out INT OUTPUT AS SELECT 1")
    d = f.definitions[0]
    assert (d.kind, d.parts, d.line) == ("proc", ("Sales", "usp_Get"), 1)
    assert d.props["parameters"] == ["@id INT", "@name NVARCHAR(50)", "@out INT"]


@pytest.mark.parametrize("sql,kind", [
    ("CREATE FUNCTION dbo.f (@a INT) RETURNS INT AS BEGIN RETURN 1 END", "scalar"),
    ("CREATE FUNCTION dbo.f (@a INT) RETURNS TABLE AS RETURN (SELECT 1 x)", "inline_table"),
    ("CREATE FUNCTION dbo.f (@a INT) RETURNS @t TABLE (x INT) AS BEGIN RETURN END", "multi_statement_table"),
])
def test_function_kinds(sql, kind):
    d = scan(sql).definitions[0]
    assert d.kind == "func" and d.props["function_kind"] == kind


def test_view_and_trigger_definitions():
    f = scan("CREATE VIEW v.x WITH SCHEMABINDING AS SELECT a FROM dbo.T\nGO\nCREATE TRIGGER dbo.trg ON dbo.T AFTER INSERT AS UPDATE dbo.Audit SET n = 1")
    assert [(d.kind, d.parts) for d in f.definitions] == [("view", ("v", "x")), ("trigger", ("dbo", "trg"))]
    assert f.definitions[1].trigger_table == ("dbo", "T")
    assert [(r.kind, ".".join(r.parts), r.owner) for r in f.refs] == [("read", "dbo.T", 0), ("write", "dbo.Audit", 1)]


def test_create_table_columns_types_and_keys():
    f = scan("""CREATE TABLE [dbo].[Orders] (
      [OrderId] INT IDENTITY(1,1) NOT NULL,
      CustomerId int NOT NULL,
      Note nvarchar(max) NULL,
      Total decimal(18, 2) CONSTRAINT DF_t DEFAULT (0),
      Doubled AS ([Total] * 2) PERSISTED,
      Code [dbo].[CodeType] NOT NULL PRIMARY KEY,
      CONSTRAINT [PK_Orders] PRIMARY KEY CLUSTERED ([OrderId] ASC, CustomerId),
      CONSTRAINT FK_C FOREIGN KEY (CustomerId) REFERENCES dbo.Customers (CustomerId) ON DELETE CASCADE,
      INDEX ix NONCLUSTERED (Note)
    ) ON [PRIMARY] TEXTIMAGE_ON [PRIMARY];""")
    d = f.definitions[0]
    cols = {c.name: c for c in d.columns}
    assert list(cols) == ["OrderId", "CustomerId", "Note", "Total", "Doubled", "Code"]
    assert (cols["OrderId"].data_type, cols["OrderId"].identity, cols["OrderId"].nullable, cols["OrderId"].primary_key) == ("INT", True, False, True)
    assert cols["CustomerId"].primary_key and cols["Note"].nullable is True and cols["Note"].data_type == "nvarchar(max)"
    assert cols["Total"].data_type == "decimal(18,2)" and cols["Total"].nullable is None
    assert cols["Doubled"].computed and cols["Doubled"].data_type is None
    assert cols["Code"].data_type == "dbo.CodeType" and cols["Code"].primary_key
    assert [(fk.columns, fk.ref, fk.ref_columns, fk.name) for fk in d.foreign_keys] == [(["CustomerId"], ("dbo", "Customers"), ["CustomerId"], "FK_C")]
    assert f.refs == []                                                       # the filegroup, FK target and index are not references


def test_inline_and_composite_foreign_keys_and_alter_table():
    f = scan("CREATE TABLE dbo.C (a INT REFERENCES dbo.P (id), b INT, c INT, FOREIGN KEY (b, c) REFERENCES dbo.Q (x, y))\nGO\n"
             "ALTER TABLE dbo.L WITH CHECK ADD CONSTRAINT FK_L FOREIGN KEY (oid) REFERENCES dbo.O (id)")
    d = f.definitions[0]
    assert [(fk.columns, fk.ref, fk.ref_columns) for fk in d.foreign_keys] == [(["a"], ("dbo", "P"), ["id"]), (["b", "c"], ("dbo", "Q"), ["x", "y"])]
    assert [(t, fk.columns, fk.ref, fk.name) for t, fk in f.alter_foreign_keys] == [(("dbo", "L"), ["oid"], ("dbo", "O"), "FK_L")]
    assert ("dbo", "L") in f.ddl_names and ("dbo", "O") in f.ddl_names


def test_system_versioning_and_memory_optimized_options():
    f = scan("CREATE TABLE dbo.T (a INT NOT NULL PRIMARY KEY, f DATETIME2 GENERATED ALWAYS AS ROW START, t DATETIME2 GENERATED ALWAYS AS ROW END, "
             "PERIOD FOR SYSTEM_TIME (f, t)) WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = [dbo].[T_Archive]), MEMORY_OPTIMIZED = ON)")
    d = f.definitions[0]
    assert d.history_table == ("dbo", "T_Archive") and d.props == {"memory_optimized": True, "system_versioned": True}
    assert [c.name for c in d.columns] == ["a", "f", "t"]
    assert f.refs == []


def test_default_constraint_function_belongs_to_the_table():
    f = scan("CREATE TABLE dbo.T (a INT, b INT DEFAULT (dbo.fnNext()), c AS (dbo.fnCalc(a)))")
    assert [(r.kind, ".".join(r.parts), r.owner) for r in f.refs] == [("exec", "dbo.fnNext", 0), ("exec", "dbo.fnCalc", 0)]


def test_temp_tables_indexes_and_other_ddl_are_not_definitions():
    f = scan("CREATE TABLE #t (a INT)\nCREATE TABLE @x\nCREATE UNIQUE NONCLUSTERED INDEX ix ON dbo.T (a)\nCREATE STATISTICS s ON dbo.T (a)\n"
             "ALTER TABLE dbo.T ADD b INT\nDROP TABLE dbo.Old")
    assert f.definitions == [] and f.refs == []
    assert ("dbo", "T") in f.ddl_names


def test_synonyms_sequences_types_and_schemas():
    f = scan("CREATE SYNONYM dbo.Remote FOR OtherDb.dbo.Orders\nGO\nCREATE SEQUENCE dbo.seq AS INT START WITH 1\nGO\n"
             "CREATE TYPE dbo.Ids AS TABLE (id INT)\nGO\nCREATE SCHEMA Sales AUTHORIZATION dbo\nGO\nCREATE PARTITION SCHEME PS AS PARTITION PF ALL TO ([PRIMARY])")
    assert [(d.kind, d.other, d.parts) for d in f.definitions] == [
        ("other", "synonym", ("dbo", "Remote")), ("other", "sequence", ("dbo", "seq")), ("other", "type", ("dbo", "Ids")),
        ("other", "schema", ("Sales",)), ("other", "partition", ("PS",))]
    assert f.definitions[0].synonym_for == ("OtherDb", "dbo", "Orders")


def test_references_follow_the_latest_routine_when_there_is_no_go():
    f = scan("CREATE PROC a AS SELECT * FROM dbo.T1\nCREATE PROC b AS SELECT * FROM dbo.T2")
    assert [(".".join(r.parts), r.owner) for r in f.refs] == [("dbo.T1", 0), ("dbo.T2", 1)]


def test_loose_statements_have_no_owner():
    f = scan("INSERT INTO dbo.Seed VALUES (1)\nGO\nEXEC dbo.usp_Init")
    assert [(r.kind, r.owner) for r in f.refs] == [("write", None), ("exec", None)]


def test_line_numbers_and_snippets_point_at_the_reference():
    f = scan("CREATE PROC p AS\nBEGIN\n  SELECT 1;\n  SELECT *\n    FROM dbo.Deep -- here\nEND")
    r = f.refs[0]
    assert r.line == 5 and r.snippet == "FROM dbo.Deep -- here"


def test_malformed_sql_never_raises():
    for sql in ["", "GO", "CREATE", "CREATE PROC", "CREATE TABLE", "CREATE TABLE dbo.T (", "SELECT * FROM", "INSERT INTO", "UPDATE", "EXEC",
                "FROM JOIN FROM", "((((", "'unterminated", "/* open", "ALTER TABLE", "MERGE", "x.y(((", "REFERENCES", "WITH x AS (", "CREATE TRIGGER t ON",
                "CREATE FUNCTION f RETURNS", "\x00\x01 garbage \xff", "SELECT $(Undefined) FROM $(X).$(Y)"]:
        scan(sql)


# ---------------- found on held-out T-SQL (samples never used to tune the scanner) ----------------
@pytest.mark.parametrize("sql", [
    "CREATE USER WebUser FROM LOGIN WebLogin",
    "CREATE USER u FROM CERTIFICATE c",
    "RESTORE DATABASE db FROM DISK = 'c:\\x.bak'",
    "RESTORE DATABASE db FROM URL = 'https://x/y.bak'",
    "CREATE LOGIN [CORP\\u] FROM WINDOWS",
    "CREATE USER u FROM EXTERNAL PROVIDER",
])
def test_from_in_security_and_backup_statements_is_not_a_table(sql):
    assert refs(sql) == []


def test_create_external_table_is_a_table_definition():
    f = scan("CREATE EXTERNAL TABLE ext.Trip (Id INT NOT NULL, Name NVARCHAR(10)) WITH (LOCATION = '/', DATA_SOURCE = Src, FILE_FORMAT = Fmt)")
    d = f.definitions[0]
    assert (d.kind, d.parts, d.props, [c.name for c in d.columns]) == ("table", ("ext", "Trip"), {"external": True}, ["Id", "Name"])
    assert f.refs == []


def test_statements_after_use_in_the_same_batch_are_scanned():
    """`USE db` then a CREATE TABLE and an INSERT with no GO between them (found on a real corpus: the whole rest of the batch was skipped)."""
    from legacy_graph.adapters.tsql.preprocess import split_script
    from legacy_graph.adapters.tsql.scanner import scan_script
    sql = "use [IBatisNet]\nCREATE TABLE [dbo].[Coupons] (\n [a] [int] NOT NULL\n)\nINSERT INTO [dbo].[Coupons] VALUES (1)\n"
    f = scan_script("c.sql", sql, split_script(sql), {})
    assert [(d.kind, d.parts, d.use_db) for d in f.definitions] == [("table", ("dbo", "Coupons"), "IBatisNet")]
    assert [(r.kind, r.parts) for r in f.refs] == [("write", ("dbo", "Coupons"))] and f.use_databases == ["IBatisNet"]
