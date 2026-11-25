"""The pure readers behind the project-build adapter: path index, MSBuild, solution, VB6."""
from __future__ import annotations

import pytest

from legacy_graph.adapters import msbuild, sln, vb6
from legacy_graph.adapters.pathindex import PathIndex, glob_to_regex

MSB = 'xmlns="http://schemas.microsoft.com/developer/msbuild/2003"'


# ---------------- path index ----------------
@pytest.fixture
def ix():
    return PathIndex(["Common/Foo.csproj", "src/a/X.cs", "src/a/b/Y.CS", "src/obj/Z.cs", "Scripts/a/x.js", "Scripts/x.js", ".hidden/f.txt"])


def test_resolution_is_case_insensitive_and_returns_the_path_as_on_disk(ix):
    assert ix.resolve("app", "..\\common\\FOO.CSPROJ") == (["Common/Foo.csproj"], None)
    assert ix.resolve("", ".hidden/f.txt") == ([".hidden/f.txt"], None)         # a leading dot is not stripped


@pytest.mark.parametrize("include,expected", [
    ("src/**/*.cs", ["src/a/b/Y.CS", "src/a/X.cs", "src/obj/Z.cs"]),
    ("src/*/*.cs", ["src/a/X.cs", "src/obj/Z.cs"]),
    ("src/a/?.cs", ["src/a/X.cs"]),
    ("Scripts/**/*.js", ["Scripts/a/x.js", "Scripts/x.js"]),              # `**/` also matches zero directories
    ("**/*.js", ["Scripts/a/x.js", "Scripts/x.js"]),
    ("src/a/*.js", []),
])
def test_globs(ix, include, expected):
    found, problem = ix.resolve("", include)
    assert found == expected and problem == (None if expected else "missing")


def test_glob_star_does_not_cross_directories():
    rx = glob_to_regex("a/*.cs")
    assert rx.match("a/x.cs") and not rx.match("a/b/x.cs")


@pytest.mark.parametrize("base,include,problem", [
    ("app", "..\\..\\x.cs", "outside"), ("", "C:\\x\\y.cs", "outside"), ("", "/etc/passwd", "outside"), ("", "\\\\srv\\share\\x", "outside"),
    ("", "$(SolutionDir)x.cs", "variable"), ("", "@(Compile)", "variable"), ("", "nope.cs", "missing"), ("", "  ", "missing"),
])
def test_unresolvable_paths_are_classified_not_guessed(ix, base, include, problem):
    assert ix.resolve(base, include) == ([], problem)


def test_paths_that_differ_only_by_case_are_recorded(ix):
    both = PathIndex(["a/X.cs", "a/x.cs"])
    assert len(both) == 1 and both.case_collisions == [("a/X.cs", "a/x.cs")]


# ---------------- MSBuild ----------------
OLD = f"""<?xml version="1.0" encoding="utf-8"?>
<Project ToolsVersion="4.0" {MSB}>
  <PropertyGroup><RootNamespace>Acme</RootNamespace><AssemblyName>$(RootNamespace).Core</AssemblyName><TargetFrameworkVersion>v4.7.2</TargetFrameworkVersion></PropertyGroup>
  <PropertyGroup Condition=" '$(Configuration)' == 'Debug' "><OutputPath>bin\\Debug</OutputPath><AssemblyName>Other</AssemblyName></PropertyGroup>
  <Choose><When Condition="'$(X)'=='1'"><ItemGroup><Compile Include="OnlyX.cs" /></ItemGroup></When></Choose>
  <ItemGroup>
    <Reference Include="System.Data, Version=4.0.0.0, Culture=neutral, PublicKeyToken=b77a5c561934e089"><HintPath>..\\x.dll</HintPath></Reference>
    <Compile Include="A.cs" />
    <Compile Include="B.cs" Condition="'$(Z)'=='1'" />
    <Compile Update="A.cs"><Visible>false</Visible></Compile>
  </ItemGroup>
  <Import Project="$(MSBuildThisFileDirectory)x.targets" />
</Project>"""


def test_old_style_project_properties_items_and_lines():
    p = msbuild.parse_msbuild(OLD.encode(), "app/App.csproj")
    assert not p.sdk_style
    assert p.prop("AssemblyName") == "Acme.Core"                       # expanded; the conditional value does not override
    assert p.prop("assemblyname") == "Acme.Core"                       # property names are case-insensitive
    assert p.prop("OutputPath") == "bin\\Debug"                        # only set under a condition: used as the fallback
    assert msbuild.target_frameworks(p) == ["net472"]
    ref = p.of_kind("Reference")[0]
    assert ref.line == 7 and ref.get("HintPath") == "..\\x.dll" and not ref.conditional
    comp = {i.include: i for i in p.of_kind("Compile")}
    assert comp["B.cs"].conditional and not comp["A.cs"].conditional
    assert comp["OnlyX.cs"].conditional                                  # inside Choose/When: which branch applies is unknown
    assert p.imports == [("$(MSBuildThisFileDirectory)x.targets", 12)]
    assert p.expand(p.imports[0][0]) == "x.targets"


def test_unknown_variables_stay_unexpanded():
    p = msbuild.parse_msbuild(b"<Project><PropertyGroup><A>$(Nope)\\x</A><B>$(B)</B></PropertyGroup></Project>", "a.csproj")
    assert p.prop("A") == "$(Nope)\\x"
    assert p.prop("B") == "$(B)"                                         # a self reference terminates


@pytest.mark.parametrize("xml", [
    '<Project Sdk="Microsoft.NET.Sdk"/>',
    '<Project><Sdk Name="Microsoft.NET.Sdk"/></Project>',
    '<Project><Import Project="Sdk.props" Sdk="Microsoft.NET.Sdk"/></Project>',
])
def test_sdk_style_is_detected_in_all_three_forms(xml):
    assert msbuild.parse_msbuild(xml.encode(), "a.csproj").sdk_style


def test_namespace_is_irrelevant():
    a = msbuild.parse_msbuild(f"<Project {MSB}><PropertyGroup><N>x</N></PropertyGroup></Project>".encode(), "a.csproj")
    b = msbuild.parse_msbuild(b"<Project><PropertyGroup><N>x</N></PropertyGroup></Project>", "a.csproj")
    assert a.prop("N") == b.prop("N") == "x"


def test_bom_is_accepted():
    assert msbuild.parse_msbuild(b"\xef\xbb\xbf<?xml version='1.0'?><Project/>", "a.csproj").path == "a.csproj"


@pytest.mark.parametrize("data,why", [
    (b"", "no root"), (b"<Project><a></Project>", "mismatched"), (b"<Other/>", "not <Project>"),
    (b'<!DOCTYPE p [<!ENTITY a "b">]><Project/>', "entity"), (b'<Project>&ext;</Project>', ""), (b"\x00\x01\x02", ""),
])
def test_unreadable_projects_raise_xml_error(data, why):
    with pytest.raises(msbuild.XmlError):
        msbuild.parse_msbuild(data, "a.csproj")


def test_xml_error_carries_the_line():
    with pytest.raises(msbuild.XmlError) as e:
        msbuild.parse_msbuild(b"<Project>\n<a>\n</Project>", "a.csproj")
    assert e.value.line == 3


def test_oversized_files_are_refused(monkeypatch):
    monkeypatch.setattr(msbuild, "MAX_BYTES", 10)
    with pytest.raises(msbuild.XmlError, match="larger"):
        msbuild.parse_msbuild(b"<Project>" + b" " * 20 + b"</Project>", "a.csproj")


@pytest.mark.parametrize("v,mon", [("v4.8", "net48"), ("v3.5", "net35"), ("v4.7.2", "net472"), ("v2.0", "net20"), ("4.0", "net40"), ("vX", None)])
def test_framework_monikers(v, mon):
    assert msbuild.framework_moniker(v) == mon


def test_sdk_target_frameworks_are_split_and_lowercased():
    p = msbuild.parse_msbuild(b'<Project Sdk="x"><PropertyGroup><TargetFrameworks>netstandard2.0;NET6.0;$(Other)</TargetFrameworks></PropertyGroup></Project>', "a.csproj")
    assert msbuild.target_frameworks(p) == ["netstandard2.0", "net6.0"]


def test_reference_include_is_split_into_name_and_info():
    assert msbuild.parse_reference("System.Data, Version=4.0.0.0, Culture=neutral") == ("System.Data", {"version": "4.0.0.0", "culture": "neutral"})
    assert msbuild.parse_reference("System") == ("System", {})


# ---------------- solution ----------------
SLN = """\ufeffMicrosoft Visual Studio Solution File, Format Version 12.00\r
VisualStudioVersion = 17.0.31903.59\r
Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Ünï", "src\\U.csproj", "{AAAA0000-0000-0000-0000-000000000001}"\r
	ProjectSection(ProjectDependencies) = postProject\r
		{BBBB0000-0000-0000-0000-000000000002} = {BBBB0000-0000-0000-0000-000000000002}\r
	EndProjectSection\r
EndProject\r
Project("{2150E333-8FDC-42A3-9474-1A3956D46DE8}") = "Folder", "Folder", "{CCCC0000-0000-0000-0000-000000000003}"\r
EndProject\r
this line is garbage\r
Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "B", "b.csproj", "{BBBB0000-0000-0000-0000-000000000002}"\r
EndProject\r
"""


def test_solution_projects_dependencies_and_versions():
    s = sln.parse_sln(SLN.encode("utf-8"))
    assert s.format_version == "12.00" and s.visual_studio_version == "17.0.31903.59"
    assert [(p.name, p.path, p.is_folder, p.line) for p in s.projects] == [
        ("Ünï", "src\\U.csproj", False, 3), ("Folder", "Folder", True, 8), ("B", "b.csproj", False, 11)]
    assert s.projects[0].depends_on == ["bbbb0000-0000-0000-0000-000000000002"] and s.projects[2].depends_on == []


def test_solution_in_ansi_code_page_and_garbage():
    s = sln.parse_sln('Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Caf\xe9", "c.csproj", "{AAAA0000-0000-0000-0000-000000000001}"\n'.encode("cp1252"))
    assert s.projects[0].name == "Café"
    assert sln.parse_sln(b"\x00\xff\xfe garbage").projects == []
    assert sln.parse_sln(b"").projects == []


# ---------------- VB6 ----------------
VBP = b"""Type=OleDll
Reference=*\\G{000204EF-0000-0000-C000-000000000046}#4.0#9#C:\\WINNT\\system32\\VBA6.DLL#Visual Basic For Applications
Reference=*\\A..\\Other\\Other.vbp
Object={831FDD16-0C5C-11D2-A9FC-0000F8754DA1}#2.0#0; MSCOMCTL.OCX
Class=CAccount; ..\\Classes\\CAccount.cls
Module=modUtil; modUtil.bas
Form=frmMain.frm
ResFile32="res.RES"
Name="AQSBiz"
Startup="Sub Main"
MajorVer=2
this is not a key value line
"""


def test_vbp_members_references_and_values():
    v = vb6.parse_vbp(VBP)
    assert [(m.kind, m.name, m.path) for m in v.members] == [
        ("class", "CAccount", "..\\Classes\\CAccount.cls"), ("module", "modUtil", "modUtil.bas"), ("form", None, "frmMain.frm"), ("resfile32", None, "res.RES")]
    assert [(r.guid, r.version, r.name, r.dll) for r in v.references] == [
        ("000204ef-0000-0000-c000-000000000046", "4.0", "Visual Basic For Applications", "VBA6.DLL"),
        ("831fdd16-0c5c-11d2-a9fc-0000f8754da1", "2.0", "MSCOMCTL.OCX", "MSCOMCTL.OCX")]
    assert v.project_refs == [("..\\Other\\Other.vbp", 3)]
    assert v.name == "AQSBiz" and v.type == "OleDll" and v.values["startup"] == "Sub Main" and v.values["majorver"] == "2"


@pytest.mark.parametrize("text,out", [
    ('Type=OleDll\nName="A"\nExeName32="A2.dll"', ("A2.dll", False)),
    ('Type=OleDll\nName="A"', ("A.dll", True)), ('Type=Exe\nName="A"', ("A.exe", True)),
    ('Type=Control\nName="A"', ("A.ocx", True)), ("Type=Exe", (None, True)),
])
def test_vb6_output_name(text, out):
    assert vb6.parse_vbp(text.encode()).output_name == out


def test_vbp_in_ansi_code_page():
    v = vb6.parse_vbp('Name="Caf\xe9"'.encode("cp1252"))
    assert v.name == "Café"


def test_vbg_projects_and_startup():
    g = vb6.parse_vbg(b"VBGROUP 5.0\nStartupProject=App\\App.vbp\nProject=App\\App.vbp\nProject=*\\A..\\Lib\\Lib.vbp\n")
    assert g.startup == "App\\App.vbp" and g.projects == [("App\\App.vbp", 3), ("..\\Lib\\Lib.vbp", 4)]


def test_a_doctype_that_only_names_a_dtd_is_accepted_and_never_fetched():
    xml = (b'<?xml version="1.0"?>\n<!DOCTYPE sqlMap PUBLIC "-//ibatis.apache.org//DTD SQL Map 2.0//EN" "http://ibatis.apache.org/dtd/sql-map-2.dtd">\n'
           b'<sqlMap namespace="A"><select id="x">select 1</select></sqlMap>')
    root = msbuild.parse_xml(xml)                                  # no network access: expat does not load external DTDs
    assert root.tag == "sqlMap" and root.attrs["namespace"] == "A" and root.children[0].text == "select 1"


def test_billion_laughs_is_refused_by_the_entity_declaration():
    bomb = b'<!DOCTYPE l [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]><l>&b;</l>'
    with pytest.raises(msbuild.XmlError, match="entity declarations"):
        msbuild.parse_xml(bomb)


def test_content_keeps_text_and_child_elements_in_document_order():
    root = msbuild.parse_xml(b"<s>select * from A <d>where x = 1</d> order by y <i/> end</s>")
    assert root.all_text() == "select * from A where x = 1 order by y  end"
    assert [c if isinstance(c, str) else c.tag for c in root.content] == ["select * from A ", "d", " order by y ", "i", " end"]
