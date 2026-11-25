"""Lexical facts from VBScript and VB6: procedures, classes, creation, receivers, SQL strings, page references."""
from __future__ import annotations

import pytest

from legacy_graph.adapters.vbasp import vbparse


def parse(code: str, kind: str = "asp") -> vbparse.FileModel:
    return vbparse.parse(code, kind)


def proc(fm, name):
    return next(u for u in fm.units if u.name and u.name.casefold() == name.casefold())


def sql(fm):
    return sorted((s.kind, s.name, s.via) for u in fm.units for s in u.sql)


CODE = """
Dim top1
Sub Alpha(a, ByVal b)
  Dim local
  Beta a
  Call Gamma(b)
  x = Delta(1) + local
End Sub
Private Function Beta(x)
  Beta = x
End Function
Public Property Get Prop
  Prop = 1
End Property
Property Let Prop(v)
End Property
Class Widget
  Private m_x
  Public Sub Run
    Alpha 1
  End Sub
End Class
Sub OneLiner : Beta 2 : End Sub
"""


def test_procedures_classes_and_ownership():
    fm = parse(CODE)
    names = [(u.name, u.proc_kind, u.vis, u.cls, u.arity) for u in fm.units if u.kind == "proc"]
    assert names == [("Alpha", "sub", "public", None, 2), ("Beta", "function", "private", None, 1), ("Prop", "property", "public", None, 0),
                     ("Prop", "property", "public", None, 1), ("Run", "sub", "public", "Widget", 0), ("OneLiner", "sub", "public", None, 0)]
    assert set(fm.classes) == {"widget"} and fm.classes["widget"].fields == {"m_x": 18}
    assert fm.units[1].line == 3 and fm.units[1].end == 8


def test_identifiers_are_candidate_calls_unless_declared_assigned_or_members():
    fm = parse(CODE)
    a = proc(fm, "Alpha")
    assert {"beta", "gamma", "delta", "a", "b"} <= set(a.idents) and "x" not in a.idents          # `x = ...` is an assignment target
    assert "local" in a.locals and "a" in a.locals and "b" in a.locals          # parameters and Dim are locals
    assert "alpha" not in proc(fm, "Beta").idents and "beta" not in proc(fm, "Beta").idents          # `Beta = x` assigns the return value
    assert "alpha" in proc(fm, "Run").idents


def test_strings_comments_and_member_names_are_not_identifiers():
    fm = parse('Sub A\n  Response.Write "Beta is here" \' Gamma\n  x = obj.Delta\nEnd Sub')
    a = proc(fm, "A")
    assert "beta" not in a.idents and "gamma" not in a.idents and "delta" not in a.idents and "obj" in a.idents


def test_names_are_case_insensitive_and_keep_the_first_spelling():
    fm = parse("Sub A\n  FOO\n  foo\n  Foo\nEnd Sub")
    a = proc(fm, "A")
    assert list(a.idents) == ["foo"] and a.spelling["foo"] == "FOO"


# ---- object creation

def creations(code, kind="asp"):
    fm = parse(code, kind)
    return [(c.kind, c.value) for u in fm.units for c in u.creations]


def test_createobject_with_literals_and_concatenated_literals():
    assert creations('Set a = Server.CreateObject("Acme.Orders")\nSet b = CreateObject("Scr" & "ipting." & "Dictionary")\nSet c = WScript.CreateObject("WScript.Shell")') == [
        ("progid", "Acme.Orders"), ("progid", "Scripting.Dictionary"), ("progid", "WScript.Shell")]


def test_createobject_is_case_insensitive_and_found_inside_expressions():
    assert creations('x = server.CREATEOBJECT("A.B").Name\nWith CreateObject("C.D")\n.Go\nEnd With') == [("progid", "A.B"), ("progid", "C.D")]


@pytest.mark.parametrize("arg", ["progName", '"Acme." & name', 'Request("p")', 'GetProg()'])
def test_a_non_literal_createobject_argument_is_late_bound_never_guessed(arg):
    cs = creations(f"Set o = CreateObject({arg})")
    assert len(cs) == 1 and cs[0][0] == "late"


def test_new_and_dim_as_new():
    assert creations("Set a = New cls_db\nDim b As New Acme.Thing, c As Other") == [("new", "cls_db"), ("new", "Acme.Thing")]


def test_receiver_types_from_assignments():
    fm = parse('Dim a, b\nSet a = Server.CreateObject("A.B")\nSet b = New Foo\nSet a = Nothing\nSub P\n  Dim c As Foo\n  Set c = Nothing\nEnd Sub')
    assert fm.units[0].assigns == [("a", ("progid", "A.B")), ("b", ("class", "Foo"))]
    assert fm.units[1].assigns == [("c", ("class", "Foo"))]


def test_unknown_assignments_make_a_receiver_unknown():
    fm = parse("Set a = GetThing()\nSet b = CreateObject(x)")
    assert fm.units[0].assigns == [("a", ("?",)), ("b", ("late",))]


def test_member_calls_on_receivers_with_blocks_and_chains():
    fm = parse('Set o = CreateObject("A.B")\no.Go 1\nWith o\n  .Stop\nEnd With\nx = CreateObject("C.D").Run')
    members = [(m[0], m[1]) for m in fm.units[0].members]
    assert ("o", "go") in members and ("o", "stop") in members and (("progid", "C.D"), "run") in members


# ---- SQL in strings

def test_ado_execute_open_and_commandtext_with_literals():
    fm = parse('''conn.Execute "UPDATE dbo.Orders SET a = 1 WHERE id = " & id
Set rs = conn.Execute("SELECT * FROM Customers c JOIN [Orders] o ON o.cid = c.id")
rs.Open "select a from v_items", conn
cmd.CommandText = "DELETE FROM dbo.Log"''')
    assert sql(fm) == [("sql_read", "Customers", "literal"), ("sql_read", "Orders", "literal"), ("sql_read", "v_items", "literal"),
                       ("sql_write", "dbo.Log", "commandtext"), ("sql_write", "dbo.Orders", "literal")]


def test_stored_procedures_by_option_or_commandtype_and_exec_text():
    fm = parse('''conn.Execute "dbo.usp_One", , adCmdStoredProc
conn.Execute "EXEC dbo.usp_Two 5"
rs.Open "usp_Three", conn, , , 4
cmd.CommandType = adCmdStoredProc
cmd.CommandText = "usp_Four"
other.CommandText = "just_a_table"''')
    assert sql(fm) == sorted([("sql_exec", "dbo.usp_One", "literal"), ("sql_exec", "dbo.usp_Two", "literal"), ("sql_exec", "usp_Four", "commandtext"),
                              ("sql_exec", "usp_Three", "literal")])
    assert fm.units[0].counts["commandtext_bare_name_without_type"] == 1     # `other` never said CommandType: a bare name is not taken for a procedure


def test_with_block_commandtext_and_commandtype():
    fm = parse('With cmd\n  .CommandType = adCmdStoredProc\n  .CommandText = "dbo.usp_Five"\nEnd With\nWith cmd2\n  .CommandText = "UPDATE dbo.T SET a = 1"\nEnd With')
    assert sql(fm) == [("sql_exec", "dbo.usp_Five", "commandtext"), ("sql_write", "dbo.T", "commandtext")]


def test_sql_held_in_variables_assigned_in_the_same_procedure():
    fm = parse('''Sub A
  sql = "SELECT a FROM t1 "
  sql = sql & " WHERE b = " & v
  If z Then sql = sql & " UNION SELECT c FROM t2"
  Set rs = conn.Execute(sql)
  sql = "DELETE FROM t3"
  conn.Execute sql
End Sub''')
    # flow-insensitive "may" semantics: a variable that holds several texts stands for each of them at a sink that names it alone, so the second
    # sink reports the first text again (one edge per pair after linking, so nothing is added)
    assert set(sql(fm)) == {("sql_read", "t1", "variable"), ("sql_read", "t2", "variable"), ("sql_write", "t3", "variable")}
    assert [(s.name, s.line) for s in proc(fm, "A").sql if s.kind == "sql_write"] == [("t3", 7)]
    assert proc(fm, "A").counts["sql_texts_with_variable_parts"] >= 1


def test_a_variable_with_several_texts_is_dynamic_inside_a_larger_expression_and_redirects_never_use_variables():
    fm = parse('Sub A\n  q = "SELECT a FROM t1"\n  q = "SELECT b FROM t2"\n  conn.Execute "SELECT * FROM (" & q & ") x"\n  r = "a.asp?"\n  Response.Redirect r\nEnd Sub')
    assert [(s.kind, s.name) for u in fm.units for s in u.sql] == []
    assert proc(fm, "A").page_refs == [("redirect", None, 6)]


def test_vbcrlf_and_chr_join_pieces_without_gluing_words():
    fm = parse('conn.Execute "SELECT a" & vbCrLf & "FROM dbo.T" & Chr(10) & "WHERE x = 1"')
    assert sql(fm) == [("sql_read", "dbo.T", "literal")]


def test_names_built_from_variables_are_counted_not_reported():
    fm = parse('conn.Execute "SELECT * FROM " & tbl & " WHERE a = 1"\nconn.Execute "SELECT * FROM prefix_" & suffix\nconn.Execute "SELECT * FROM real_t WHERE a=" & v')
    assert sql(fm) == [("sql_read", "real_t", "literal")]
    assert fm.units[0].counts["sql_dynamic_names"] == 2


def test_strings_that_are_not_sql_are_ignored():
    fm = parse('re.Execute "a+b"\nServer.Execute "page.asp"\nconn.Open "Provider=SQLOLEDB;Data Source=x"\nx.Execute "from nowhere to somewhere"')
    assert sql(fm) == []                                  # only text that starts like a SQL statement is scanned; `Server.Execute` is a page call


# ---- page references

def test_redirect_transfer_and_execute_with_literal_targets():
    fm = parse('Response.Redirect "a.asp"\nServer.Transfer "b.asp"\nServer.Execute("c.asp")\nResponse.Redirect "d.asp?x=" & v\nResponse.Redirect v & ".asp"\nresponse.redirect (p)')
    assert [(h, t) for h, t, _ in fm.units[0].page_refs] == [("redirect", "a.asp"), ("transfer", "b.asp"), ("execute", "c.asp"), ("redirect", "d.asp"),
                                                             ("redirect", None), ("redirect", None)]


# ---- VB6

CLS = '''VERSION 1.0 CLASS
BEGIN
  MultiUse = -1  'True
END
Attribute VB_Name = "Orders"
Attribute VB_Creatable = True
Attribute VB_Exposed = True
Option Explicit
Implements IThing
Private Declare Function GetTickCount Lib "kernel32" () As Long
Public Enum Color
  Red = 1
  Green
End Enum
Private Type Pt
  X As Long
End Type
Private WithEvents m_ev As Foo
Private m_cn As ADODB.Connection
Public Property Get Name() As String
Attribute Name.VB_UserMemId = 0
  Name = "x"
End Property
Public Sub Run(ByVal id As Long, Optional c As Other = Nothing)
  On Error GoTo Handler
  Set m_cn = New ADODB.Connection
  Dim x As Widget
  Exit Sub
Handler:
  Err.Raise 5
End Sub
'''


def test_vb6_class_header_attributes_members_and_declarations_skipped():
    fm = parse(CLS, "cls")
    assert fm.attrs["vb_name"] == "Orders" and fm.attrs["vb_creatable"] == "True" and fm.attrs["vb_exposed"] == "True"
    assert set(fm.classes) == {"orders"} and fm.implements == [("IThing", 9)]
    ci = fm.classes["orders"]
    assert "m_cn" in ci.fields and ("m_cn", ("class", "ADODB.Connection")) in ci.field_types and "red" not in ci.fields
    assert [(u.name, u.proc_kind, u.cls) for u in fm.units if u.kind == "proc"] == [("Name", "property", "Orders"), ("Run", "sub", "Orders")]
    run = proc(fm, "Run")
    assert ("id", ("class", "Long")) not in run.assigns                       # basic types carry no class
    assert ("c", ("class", "Other")) in run.assigns and ("x", ("class", "Widget")) in run.assigns
    assert fm.counts["api_declares"] == 1
    assert "handler" not in run.idents and "err" in run.idents


def test_vb6_module_keeps_attribute_but_no_class():
    fm = parse('Attribute VB_Name = "Util"\nPublic Sub Log(msg As String)\nEnd Sub', "bas")
    assert fm.attrs["vb_name"] == "Util" and not fm.classes
