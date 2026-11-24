"""Parameter types read from C# and VB.NET declarations (codegraph gives none)."""
from __future__ import annotations

import pytest

from legacy_graph.adapters.codegraph.signatures import parameter_types, signature_text


def cs(decl: str, name: str, extra_before: str = ""):
    lines = (extra_before + decl).split("\n")
    return parameter_types(lines, extra_before.count("\n") + 1, name, "csharp")


@pytest.mark.parametrize("decl,name,expected", [
    ("public int Add(int a, int b)", "Add", ["int", "int"]),
    ("public void Run()", "Run", []),
    ("public static T Get<T>(this IDictionary<string, T> d, string key, T def = default(T))", "Get", ["IDictionary<string,T>", "string", "T"]),
    ("void M(ref int a, out string b, params object[] rest)", "M", ["int", "string", "object[]"]),
    ("public string F(Func<int, List<string>> cb, int? n, (int x, int y) pair)", "F", ["Func<int,List<string>>", "int?", "(int x,int y)"]),
    ("public Foo([FromBody] Dto dto, CancellationToken ct = default)", "Foo", ["Dto", "CancellationToken"]),
    ("public void Multi(\n    int a,\n    string b)\n{", "Multi", ["int", "string"]),
    ("public Mail(string to = \"a,b\", int n = 3)", "Mail", ["string", "int"]),
    ("public void Overload(System.Collections.Generic.IList<int> xs)", "Overload", ["System.Collections.Generic.IList<int>"]),
])
def test_csharp_parameter_types(decl, name, expected):
    assert cs(decl, name) == expected


def test_csharp_declaration_after_attribute_lines():
    lines = ["[HttpGet]", "[Route(\"x\")]", "public IHttpActionResult Get(int id)"]
    assert parameter_types(lines, 1, "Get", "csharp") == ["int"]


@pytest.mark.parametrize("decl,name,expected", [
    ("Public Function Total(ByVal a As Integer, ByRef b As String) As Integer", "Total", ["Integer", "String"]),
    ("Public Sub Run()", "Run", []),
    ("Public Function Get(Of T)(ByVal key As String, Optional ByVal d As T = Nothing) As T", "Get", ["String", "T"]),
    ("Private Sub Handle(ByVal sender As Object, ByVal e As System.EventArgs) Handles Btn.Click", "Handle", ["Object", "System.EventArgs"]),
    ("Public Function F(ByVal ParamArray xs() As Integer) As Integer", "F", ["Integer()"]),
])
def test_vb_parameter_types(decl, name, expected):
    assert parameter_types([decl], 1, name, "vbnet") == expected


@pytest.mark.parametrize("language,lines,name", [
    ("csharp", ["class X {"], "Missing"),
    ("csharp", ["public void M(int a"], "M"),                        # unbalanced
    ("csharp", [""], "M"),
    ("vbnet", ["Public Sub M(a)"], "M"),                              # untyped parameter: unreadable, not guessed
])
def test_unreadable_declarations_give_none(language, lines, name):
    assert parameter_types(lines, 1, name, language) is None


def test_name_must_be_a_whole_identifier():
    assert parameter_types(["public void OnAdd(int a) { Add(1); }"], 1, "Add", "csharp") is None
    assert parameter_types(["x.Add(1); public void Add(int a)"], 1, "Add", "csharp") == ["int"]


def test_signature_text():
    assert signature_text("Add", ["int", "int"]) == "Add(int,int)" and signature_text("Run", []) == "Run()"
