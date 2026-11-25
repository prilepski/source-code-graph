"""The VBScript/VB6 lexer and the classic ASP splitter."""
from __future__ import annotations

import pytest

from legacy_graph.adapters.vbasp import aspsplit, vblex


def texts(src: str) -> list[list[str]]:
    return [[t.text for t in line] for line in vblex.tokenize(src)]


def test_comments_strings_and_statement_separators():
    assert texts("x = 1 ' a comment, Sub Foo\ny = \"it's\" : z = 2") == [["x", "=", "1"], ["y", "=", "it's"], ["z", "=", "2"]]
    assert texts('s = "say ""hi"""') == [["s", "=", 'say "hi"']]
    assert texts("Rem a comment line\nx = 1") == [["x", "=", "1"]]
    assert texts("Remedy = 1") == [["Remedy", "=", "1"]]                      # not a Rem comment


def test_line_continuation_joins_logical_lines_and_keeps_physical_numbers():
    lines = vblex.tokenize('sql = "a" & _\n      "b" & _\n      "c"\nnext = 1')
    assert [[t.text for t in l] for l in lines] == [["sql", "=", "a", "&", "b", "&", "c"], ["next", "=", "1"]]
    assert [t.line for t in lines[0]] == [1, 1, 1, 1, 2, 2, 3]
    assert lines[1][0].line == 4


def test_unterminated_string_ends_at_the_line_end():
    assert texts('x = "oops\ny = 1') == [["x", "=", "oops"], ["y", "=", "1"]]


def test_labels_are_not_calls_but_named_arguments_and_cases_are_not_labels():
    toks = vblex.tokenize("ErrHandler:\nx = f(a:=1)\nCase 1: Foo")
    assert toks[0][0].kind == "label"
    assert [t.text for t in toks[1]] == ["x", "=", "f", "(", "a", ":=", "1", ")"]
    assert [t.text for t in toks[2]] == ["Case", "1"] and [t.text for t in toks[3]] == ["Foo"]


def test_numbers_dates_hex_and_type_characters():
    toks = vblex.tokenize("a = &H1F + #1/2/2000# + 1.5e3 + Left$(s, 1)")[0]
    assert [(t.kind, t.text) for t in toks if t.kind in ("num", "date")] == [("num", "&H1F"), ("date", "#1/2/2000#"), ("num", "1.5e3"), ("num", "1")]
    assert any(t.text == "Left$" for t in toks)


def test_bracketed_names_and_crlf():
    assert texts("[end] = 1\r\nx = 2\r\n") == [["end", "=", "1"], ["x", "=", "2"]]


# ---- ASP splitter

PAGE = """<%@ Language="VBScript" CodePage=65001 %>
<!-- #include file="a.asp" -->
<html><% If x Then %>
<b><%= name %></b>
<% End If %>
<script runat="server" language="vbscript">
Sub Foo
End Sub
</script>
<script type="text/javascript" src="a.js"><%= extra %></script>
<!--#include virtual="/inc/b.asp"-->
</html>
"""


def test_blocks_directives_and_lines():
    p = aspsplit.split(PAGE)
    assert p.directives == {"language": "VBScript", "codepage": "65001"} and p.language == "vbscript"
    assert [(b.kind, b.line, b.text.strip()) for b in p.blocks] == [
        ("code", 3, "If x Then"), ("expr", 4, "name"), ("code", 5, "End If"), ("script", 6, "Sub Foo\nEnd Sub"), ("expr", 10, "extra")]
    assert p.client_scripts == 1


def test_includes_and_their_lines():
    p = aspsplit.split(PAGE)
    assert [(i.how, i.path, i.line, i.dynamic, i.in_code) for i in p.includes] == [("file", "a.asp", 2, False, False), ("virtual", "/inc/b.asp", 11, False, False)]


def test_html_view_masks_server_code_and_keeps_line_numbers():
    p = aspsplit.split(PAGE)
    assert p.html.count("\n") == PAGE.count("\n")
    assert "If x Then" not in p.html and aspsplit.MASK in p.html and '<script type="text/javascript" src="a.js">' in p.html


def test_an_include_inside_a_code_block_is_still_an_include_and_is_flagged():
    p = aspsplit.split('<% \' <!-- #include file="x.asp" -->\ny = 1 %>')
    assert [(i.path, i.in_code) for i in p.includes] == [("x.asp", True)]


def test_an_include_whose_path_holds_server_code_is_dynamic():
    p = aspsplit.split('<!-- #include file="<%= dir %>/x.asp" -->')
    assert [(i.dynamic) for i in p.includes] == [True]


def test_server_script_with_src_is_an_include_and_jscript_blocks_are_marked():
    p = aspsplit.split('<script runat="server" src="lib.vbs"></script><script runat="server" language="JScript">var a;</script>')
    assert [(i.how, i.path) for i in p.includes] == [("script_src", "lib.vbs")]
    assert [b.lang for b in p.blocks] == ["vbscript", "jscript"]


def test_jscript_page_language_and_global_asa_objects():
    p = aspsplit.split('<%@ language=JScript %><% var a = 1; %><object runat="server" scope="session" id="o" progid="Acme.Counter"></object>')
    assert p.language == "jscript" and [b.lang for b in p.blocks] == ["jscript"]
    assert [(o.id, o.progid, o.scope) for o in p.objects] == [("o", "Acme.Counter", "session")]


def test_unterminated_block_takes_the_rest_of_the_file():
    p = aspsplit.split("<html><% x = 1\ny = 2")
    assert p.unterminated == 1 and [b.text for b in p.blocks] == [" x = 1\ny = 2"]


def test_a_block_ends_at_the_first_percent_gt_even_inside_a_string():
    p = aspsplit.split('<% x = "100%> done" %>rest')
    assert [b.text for b in p.blocks] == [' x = "100']


@pytest.mark.parametrize("nl", ["\n", "\r\n", "\r"])
def test_line_endings_do_not_matter(nl):
    p = aspsplit.split(PAGE.replace("\n", nl))
    assert [(b.kind, b.line) for b in p.blocks] == [("code", 3), ("expr", 4), ("code", 5), ("script", 6), ("expr", 10)]
