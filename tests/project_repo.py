"""A small repository of solutions and projects for the project-build adapter tests (written to disk by `write_repo`).

Layout: one .sln with four projects (old-style C#, SDK-style C#, SQL, one missing on disk), a VB6 group with two projects,
a second solution with the same stem in another folder, and one deliberately broken project. Case differs on purpose:
`..\\LIB\\lib.csproj` is how the project file is written, `src/Lib/Lib.csproj` is how it is on disk.
"""
from __future__ import annotations

from pathlib import Path

MSB = 'xmlns="http://schemas.microsoft.com/developer/msbuild/2003"'

FILES: dict[str, str] = {
    "App.sln": """Microsoft Visual Studio Solution File, Format Version 12.00
# Visual Studio 2013
VisualStudioVersion = 12.0.21005.1
Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "App", "src\\app\\App.csproj", "{11111111-1111-1111-1111-111111111111}"
	ProjectSection(ProjectDependencies) = postProject
		{22222222-2222-2222-2222-222222222222} = {22222222-2222-2222-2222-222222222222}
	EndProjectSection
EndProject
Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Lib", "src\\Lib\\Lib.csproj", "{22222222-2222-2222-2222-222222222222}"
EndProject
Project("{00D1A9C2-B5F0-4AF3-8072-F6C62B433612}") = "Db", "db\\Db.sqlproj", "{33333333-3333-3333-3333-333333333333}"
EndProject
Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Gone", "src\\Gone\\Gone.csproj", "{44444444-4444-4444-4444-444444444444}"
EndProject
Project("{2150E333-8FDC-42A3-9474-1A3956D46DE8}") = "Solution Items", "Solution Items", "{55555555-5555-5555-5555-555555555555}"
EndProject
Project("{E24C65DC-7377-472B-9ABA-BC803B73C61A}") = "WebSite", "http://localhost/site", "{66666666-6666-6666-6666-666666666666}"
EndProject
Project("{8BC9CEB8-8B4A-11D0-8D11-00A0C9091BC7}") = "Native", "native\\Native.vcxproj", "{77777777-7777-7777-7777-777777777777}"
EndProject
""",
    "other/App.sln": """Microsoft Visual Studio Solution File, Format Version 12.00
Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Lib", "..\\src\\Lib\\Lib.csproj", "{22222222-2222-2222-2222-222222222222}"
EndProject
""",
    "src/App/App.csproj": f"""<?xml version="1.0" encoding="utf-8"?>
<Project ToolsVersion="4.0" DefaultTargets="Build" {MSB}>
  <PropertyGroup>
    <ProjectGuid>{{11111111-1111-1111-1111-111111111111}}</ProjectGuid>
    <OutputType>Exe</OutputType>
    <RootNamespace>Acme</RootNamespace>
    <AssemblyName>$(RootNamespace).App</AssemblyName>
    <TargetFrameworkVersion>v4.8</TargetFrameworkVersion>
  </PropertyGroup>
  <PropertyGroup Condition=" '$(Configuration)|$(Platform)' == 'Debug|AnyCPU' "><OutputPath>bin\\Debug\\</OutputPath></PropertyGroup>
  <ItemGroup>
    <Reference Include="System.Data" />
    <Reference Include="Newtonsoft.Json, Version=12.0.0.0, Culture=neutral, PublicKeyToken=30ad4fe6b2a6aeed">
      <HintPath>..\\..\\packages\\Newtonsoft.Json.12.0.3\\lib\\net45\\Newtonsoft.Json.dll</HintPath>
    </Reference>
    <Reference Include="Debug.Only" Condition=" '$(Configuration)' == 'Debug' " />
    <COMReference Include="Scripting"><Guid>{{420B2830-E718-11CF-893D-00A0C9054228}}</Guid><VersionMajor>1</VersionMajor><VersionMinor>0</VersionMinor></COMReference>
    <COMReference Include="NoGuid" />
  </ItemGroup>
  <ItemGroup>
    <Compile Include="Program.cs" />
    <Compile Include="..\\Lib\\Shared.cs"><Link>Shared.cs</Link></Compile>
    <Compile Include="Missing.cs" />
    <Compile Include="$(SolutionDir)Gen.cs" />
    <Compile Include="..\\..\\..\\outside.cs" />
    <Content Include="Scripts\\**\\*.js" />
    <Content Include="web.config" Condition=" '$(Configuration)' == 'Release' " />
    <None Include="notes.txt" />
    <None Include="does-not-exist.txt" />
    <ProjectReference Include="..\\LIB\\lib.csproj"><Project>{{22222222-2222-2222-2222-222222222222}}</Project></ProjectReference>
    <ProjectReference Include="..\\Nowhere\\Nowhere.csproj" />
    <ProjectReference Include="..\\..\\..\\OtherRepo\\X.csproj" />
  </ItemGroup>
  <Import Project="$(MSBuildToolsPath)\\Microsoft.CSharp.targets" />
  <Import Project="..\\common.targets" />
  <Import Project="..\\absent.targets" />
</Project>
""",
    "src/App/Program.cs": "class Program {}\n",
    "src/App/web.config": "<configuration/>\n",
    "src/App/notes.txt": "n\n",
    "src/App/Scripts/a.js": "var a;\n",
    "src/App/Scripts/sub/b.js": "var b;\n",
    "src/App/Scripts/c.css": "x\n",
    "src/common.targets": "<Project/>\n",
    "src/Lib/Lib.csproj": """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup><TargetFrameworks>netstandard2.0;net6.0</TargetFrameworks></PropertyGroup>
  <ItemGroup>
    <Compile Remove="Legacy\\**" />
    <PackageReference Include="Dapper" Version="2.0.0" />
  </ItemGroup>
</Project>
""",
    "src/Lib/Shared.cs": "class Shared {}\n",
    "src/Lib/L.cs": "class L {}\n",
    "src/Lib/Sub/M.cs": "class M {}\n",
    "src/Lib/Legacy/Old.cs": "class Old {}\n",
    "src/Lib/obj/Debug/Gen.cs": "class Gen {}\n",
    "db/Db.sqlproj": f"""<Project DefaultTargets="Build" {MSB}>
  <PropertyGroup><Name>Db</Name><DSP>Microsoft.Data.Tools.Schema.Sql.Sql130DatabaseSchemaProvider</DSP><DefaultSchema>dbo</DefaultSchema></PropertyGroup>
  <ItemGroup>
    <Build Include="Tables\\T.sql" />
    <PostDeploy Include="Script.PostDeployment1.sql" />
    <Build Include="Tables\\Gone.sql" />
    <ArtifactReference Include="$(DacPacRootPath)\\Extensions\\Microsoft\\SQLDB\\Extensions\\SqlServer\\130\\SqlSchemas\\master.dacpac">
      <HintPath>$(DacPacRootPath)\\master.dacpac</HintPath>
      <DatabaseVariableLiteralValue>master</DatabaseVariableLiteralValue>
    </ArtifactReference>
    <SqlCmdVariable Include="Env"><DefaultValue>dev</DefaultValue><Value>$(SqlCmdVar__1)</Value></SqlCmdVariable>
    <ProjectReference Include="..\\src\\Lib\\Lib.csproj" />
  </ItemGroup>
</Project>
""",
    "db/Tables/T.sql": "CREATE TABLE dbo.T (id int)\n",
    "db/Script.PostDeployment1.sql": "PRINT 1\n",
    "native/Native.vcxproj": "<Project/>\n",
    "bad/Broken.csproj": "<Project><PropertyGroup></Project>\n",
    "bad/Bomb.csproj": '<!DOCTYPE p [<!ENTITY a "aaaa">]><Project>&a;</Project>\n',
    "vb/Group.vbg": "VBGROUP 5.0\nStartupProject=App\\App.vbp\nProject=App\\App.vbp\nProject=*\\AApp2\\X.vbp\nProject=Lib\\Lib.vbp\nProject=Missing\\M.vbp\n",
    "vb/Lib/Lib.vbp": """Type=OleDll
Reference=*\\G{000204EF-0000-0000-C000-000000000046}#4.0#9#C:\\WINNT\\system32\\VBA6.DLL#Visual Basic For Applications
Object={831FDD16-0C5C-11D2-A9FC-0000F8754DA1}#2.0#0; MSCOMCTL.OCX
Class=CFoo; CFoo.cls
Module=modUtil; modUtil.bas
Class=CGone; CGone.cls
Name="VbLib"
ExeName32="VbLib.dll"
MajorVer=1
MinorVer=2
RevisionVer=3
""",
    "vb/Lib/CFoo.cls": "Option Explicit\n",
    "vb/Lib/modUtil.bas": "Option Explicit\n",
    "vb/App/App.vbp": """Type=Exe
Reference=*\\G{11111111-2222-3333-4444-555555555555}#1.0#0#..\\bin\\VbLib.dll#VbLib
Reference=*\\A..\\Lib\\Lib.vbp
Form=frmMain.frm
Name="VbApp"
Startup="Sub Main"
""",
    "vb/App/frmMain.frm": "VERSION 5.00\n",
}


def write_repo(root: Path, extra: dict[str, str] | None = None) -> Path:
    for rel, text in {**FILES, **(extra or {})}.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))
    return root
