"""Regression tests for the T-SQL evaluation harness: the token scanner bugs found on the real corpus,
and floor thresholds on the synthetic corpus so accuracy cannot silently drop."""
from __future__ import annotations

import time

import pytest

import harness as h


def refs(sql, lib="tokscan"):
    return h.LIBS[lib](h.preprocess(sql))["refs"]


# ---- bugs found on the WideWorldImporters corpus (Phase 0 bake-off) ----
def test_execute_as_owner_is_not_a_procedure_call():
    sql = "CREATE PROCEDURE x.p\nWITH EXECUTE AS OWNER\nAS\nBEGIN SELECT 1 FROM dbo.T; END"
    assert refs(sql) == {"t"}


def test_builtin_table_valued_functions_are_not_tables():
    assert refs("SELECT * FROM OPENJSON(@j) AS j JOIN dbo.T t ON t.Id = j.id") == {"t"}


def test_update_alias_is_not_a_table():
    sql = "UPDATE c SET c.X = 1 FROM Integration.City_Staging AS c WHERE c.Y = 2"
    assert refs(sql) == {"city_staging"}


def test_bare_alias_is_not_a_table():
    assert refs("UPDATE o SET o.X = 1 FROM dbo.Orders o JOIN dbo.Lines l ON l.OrderId = o.Id") == {"orders", "lines"}


def test_next_value_for_sequence_is_a_reference():
    assert "citykey" in refs("INSERT INTO dbo.T (Id) VALUES (NEXT VALUE FOR [Sequences].[CityKey])")


def test_schema_qualified_function_call_is_a_reference():
    assert "getstateprovinceid" in refs("SELECT DataLoadSimulation.GetStateProvinceID(@x) FROM dbo.T")


def test_insert_column_list_is_not_a_function_call():
    got = refs("INSERT INTO dbo.Orders (A, B) VALUES (1, 2); CREATE TABLE dbo.X (Id INT);")
    assert got == {"orders", "x"}


def test_xml_method_calls_are_not_objects():
    assert refs("SELECT t.c.value('(@id)[1]', 'int') FROM @x.nodes('/r/i') AS t(c)") == set()


def test_scanner_is_fast_on_large_data_scripts():
    """A quadratic rescan once made the scanner 2,000 times slower on 3 MB seed-data files."""
    sql = "INSERT INTO dbo.Cities (Id, Name) VALUES (1, 'a');\n" * 30000      # about 1.5 MB
    t = time.perf_counter()
    got = refs(sql)
    assert time.perf_counter() - t < 10
    assert got == {"cities"}


# ---- accuracy floors on the synthetic corpus (26 samples, 53 expected references) ----
@pytest.mark.parametrize("lib,min_tp,max_fp,min_clean", [
    ("tokscan", 52, 2, 26),
    ("sqlfluff", 49, 3, 25),
])
def test_synthetic_corpus_floors(lib, min_tp, max_fp, min_clean):
    t = h.evaluate(lib)
    assert t["tp"] >= min_tp, t
    assert t["fp"] <= max_fp, t
    assert t["clean"] >= min_clean, t


def test_sqlglot_and_sqloxide_still_trail_sqlfluff():
    """Documents why they were not chosen; fails only if an upgrade changes the picture (then revisit the decision)."""
    fl = h.evaluate("sqlfluff")["tp"]
    assert h.evaluate("sqlglot")["tp"] < fl
    assert h.evaluate("sqloxide")["tp"] < fl
