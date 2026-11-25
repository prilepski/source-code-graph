"""Attributes and iBATIS call sites read from C#/VB.NET source text."""
from __future__ import annotations

from legacy_graph.adapters.codegraph import sourcefacts as f

CS = '''using IBatisNet.DataMapper;
class R {
    // mapper.QueryForObject("Commented", 1);
    [HttpGet]
    [WebMethod(Description="x")]
    public Account Get(int id) {
        var a = mapper.QueryForObject("Account.GetAccount", id);
        var s = "mapper.QueryForObject(\\"InString\\")";
        /* mapper.Insert("InBlock", 1); */
        return (Account) sqlMap.QueryForList<Account>("GetAll", null);
    }
    [OperationContract] int Add(int a);
    void Dyn(string name) { mapper.QueryForObject(name, 1); mapper.QueryForObject("A" + name, 1); mapper.Update(@"Verbatim.Id", 1); }
}'''


def test_calls_with_a_complete_literal_are_found_and_comments_and_strings_are_not_read():
    got = [(line, api, sid) for line, api, sid in f.ibatis_calls(CS, "csharp")]
    assert got == [(7, "QueryForObject", "Account.GetAccount"), (10, "QueryForList", "GetAll"), (13, "Update", "Verbatim.Id")]


def test_a_variable_or_a_concatenation_is_not_followed():
    assert not [c for c in f.ibatis_calls(CS, "csharp") if c[2] in ("name", "A")]


def test_common_method_names_count_only_in_files_that_mention_ibatis():
    assert f.ibatis_calls('class X { void M() { list.Insert("a", 1); db.Update("b", 2); } }', "csharp") == []


def test_vb_calls_and_vb_comments():
    vb = "Imports IBatisNet\nPublic Class A\n  Dim x = mapper.QueryForObject(\"Vb.Get\", 1)\n  ' mapper.Insert(\"Nope\", 1)\nEnd Class"
    assert f.ibatis_calls(vb, "vbnet") == [(3, "QueryForObject", "Vb.Get")]


def test_attributes_on_the_declaration_line_and_the_lines_above():
    lines = CS.split("\n")
    assert f.attributes_of(lines, 6, "csharp") == ["WebMethod", "HttpGet"]
    assert f.attributes_of(lines, 12, "csharp") == ["OperationContract"]
    assert f.attributes_of(lines, 7, "csharp") == []


def test_attribute_suffix_and_namespace_are_dropped():
    assert f.attributes_of(["[System.Web.Services.WebMethodAttribute]", "public int X() { }"], 2, "csharp") == ["WebMethod"]


def test_vb_attributes():
    assert f.attributes_of(["<WebMethod()> _", "Public Function X() As Integer"], 2, "vbnet") == ["WebMethod"]


def test_a_declaration_line_past_the_end_of_the_text_is_not_an_error():
    assert f.attributes_of(["class A {}"], 5, "csharp") == []
