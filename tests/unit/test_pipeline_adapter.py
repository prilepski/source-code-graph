"""The pipeline adapter: command-line reading, scripts, CI YAML, resolution, secrets, robustness."""
from __future__ import annotations

import json
import time

import pytest

from legacy_graph.adapters.pipeline import commands
from phase8_repo import run_adapter, write_repo

F = "file:r/"
S = "script:r/"
PL = "pipeline:r/"


def refs(line, flavor="any"):
    return [(r.kind, r.token, r.tool) for r in commands.extract(line, flavor)]


# ---------------------------------------------------------------- command lines
@pytest.mark.parametrize("line,expected", [
    ("msbuild src\\App.sln /t:Rebuild /p:Configuration=Release", [("build", "src\\App.sln", "msbuild")]),
    ("dotnet build ./src/App/App.csproj -c Release", [("build", "./src/App/App.csproj", "dotnet")]),
    ("nuget restore App.sln", [("build", "App.sln", "nuget")]),
    ('"C:\\Program Files\\VS\\devenv.exe" App.sln /build Release', [("build", "App.sln", "devenv")]),
    ("sqlcmd -S .\\SQL -d Shop -E -i db\\schema.sql", [("build", "db\\schema.sql", "sqlcmd")]),
    ("sqlcmd -i a.sql,b.sql", [("build", "a.sql", "sqlcmd"), ("build", "b.sql", "sqlcmd")]),
    ("Invoke-Sqlcmd -ServerInstance x -InputFile .\\seed.sql", [("build", ".\\seed.sql", "invoke-sqlcmd")]),
    ("call build\\prep.bat arg1", [("call", "build\\prep.bat", "call")]),
    ("start /wait deploy.cmd", [("call", "deploy.cmd", "start")]),
    ("powershell -NoProfile -ExecutionPolicy Bypass -File .\\deploy.ps1 -Env Prod", [("call", ".\\deploy.ps1", "powershell")]),
    ('cmd /c "call x.bat"', [("call", "x.bat", "cmd")]),
    ("& .\\tools\\run.ps1 -x 1", [("call", ".\\tools\\run.ps1", "&")]),
    (". .\\common.ps1", [("import", ".\\common.ps1", ".")]),
    ("Import-Module .\\Modules\\Foo\\Foo.psd1 -Force", [("import", ".\\Modules\\Foo\\Foo.psd1", "import-module")]),
    ("Import-Module dbatools", []),                                        # a module by name is not a file
    ("xcopy src\\app.config dist\\ /y", [("copy", "src\\app.config", "xcopy")]),
    ("robocopy src dist *.dll /s", []),                                     # directories and filters
    ("Copy-Item -Path .\\web.config -Destination out\\", [("copy", ".\\web.config", "copy-item")]),
    ("Get-Content .github/dbatools-library-version.json | ConvertFrom-Json", [("read", ".github/dbatools-library-version.json", "get-content")]),
    ("./scripts/build.sh --fast", [("call", "./scripts/build.sh", "run")]),
    ("build.bat && deploy.cmd", [("call", "build.bat", "run"), ("call", "deploy.cmd", "run")]),
    ("if exist prep.bat call prep.bat", [("call", "prep.bat", "call")]),
    ("echo see README.md and run x.bat", []),                               # text commands never reference anything
    ("Write-Host 'running deploy.ps1'", []),
    ("rem call old.bat", []), ("# . .\\old.ps1", []), (":: call old.bat", []),
    ("msbuild $(Solution)\\App.sln", [("build", "$(Solution)\\App.sln", "msbuild")]),     # kept as written: the caller reports it as a variable
    ("sqlcmd -P hunter2 -U sa -i x.sql", [("build", "x.sql", "sqlcmd")]),   # the password is not a word of interest
    ("sqlcmd -i \"Password=hunter2;x.sql\"", []),                          # a word that looks like a secret is dropped whole
    ("curl https://example.org/deploy.ps1", []),
    ("python tools/gen.py --out build", [("call", "tools/gen.py", "python")]),
])
def test_command_lines(line, expected):
    assert refs(line) == expected


def test_secrets_never_survive_extraction():
    for line in ["sqlcmd -S s -U sa -P S3cretPw -i db\\x.sql", "msbuild a.sln /p:Password=S3cretPw", "call x.bat S3cretPw", "nuget push a.nupkg -ApiKey S3cretPw",
                 "xcopy \\\\u:S3cretPw@host\\share\\x.config ."]:
        assert "S3cretPw" not in json.dumps(refs(line))


def test_powershell_strings_are_not_calls():
    ps = lambda line: [(r.kind, r.token, r.tool) for r in commands.extract(commands.preprocess(line, "tests", "ps"), "ps")]
    assert ps('"appveyor.common.Tests.ps1",') == [] and ps("'a.ps1'") == []                              # a bare name in a list says nothing about use
    assert ps('$p = Join-Path $PSScriptRoot "../x/step.ps1"') == [("depends", "@ROOT@/tests/../x/step.ps1", "path")]      # a path that is used, not run
    assert ps('"$PSScriptRoot\\a.ps1"') == [("depends", "@ROOT@/tests\\a.ps1", "path")]
    assert ps(". ./c.ps1") == [("import", "./c.ps1", ".")] and ps("./d.ps1 -x 1") == [("call", "./d.ps1", "run")]
    assert [(r.kind, r.tool) for r in commands.extract('"./e.sh"', "any")] == [("call", "run")]              # in YAML and batch a quoted path still runs


@pytest.mark.parametrize("line", ["Cmd = [string]$d.Cmd", "Cmd       = $x", "-ErrorAction Stop).PSObject.Properties", "$r = foo.Cmd"])
def test_text_that_looks_like_a_file_is_not_one(line):
    assert refs(line) == []


def test_variable_paths_need_a_separator_and_no_call_syntax():
    assert commands.is_variable_path("$root\\x.ps1") and commands.is_variable_path("$(Out)/a.sql") and commands.is_variable_path("%OUT%\\a.sln")
    assert not commands.is_variable_path("$result.Cmd") and not commands.is_variable_path("$wc.DownloadFile($u/x.ps1")
    assert not commands.is_variable_path("runner service is missing after config.cmd")


def test_continuations_and_quotes():
    assert refs('msbuild "My Dir\\App.sln"') == [("build", "My Dir\\App.sln", "msbuild")]
    assert commands.tokenize("a 'b c' \"d e\" f;g") == ["a", "b c", "d e", "f", ";", "g"]


# ---------------------------------------------------------------- scripts and pipelines on disk
SECRET = "S3cretPw-ZZ91"
FILES = {
    "build/ci.bat": f'''@echo off
rem call ignored.bat
set PW={SECRET}
call %~dp0prep.bat
call prep.bat
msbuild ..\\src\\App\\App.csproj /p:Configuration=Release
msbuild ..\\App.sln
sqlcmd -S . -U sa -P {SECRET} -i ..\\db\\schema.sql ^
   -i ..\\db\\seed.sql
xcopy ..\\src\\App\\Web.config out\\ /y
call "%TOOLS%\\tool.bat"
call :sub
:sub
powershell -File .\\deploy.ps1
''',
    "build/prep.bat": "echo prep\r\n",
    "build/deploy.ps1": f'''param($Env)
$password = '{SECRET}'
. $PSScriptRoot\\lib\\common.ps1
. (Join-Path $PSScriptRoot 'lib\\common2.ps1')
Import-Module "$PSScriptRoot\\..\\mods\\Foo\\Foo.psd1"
& "$root\\gen.ps1"
Invoke-Sqlcmd -ServerInstance x -Password '{SECRET}' -InputFile "$PSScriptRoot\\..\\db\\seed.sql"
$cfg = Get-Content "$PSScriptRoot\\..\\config\\app.json" | ConvertFrom-Json
Copy-Item "$PSScriptRoot\\..\\src\\App\\Web.config" -Destination C:\\inetpub\\
<# call blocked.ps1 #>
./missing.ps1
''',
    "build/lib/common.ps1": "# lib", "build/lib/common2.ps1": "", "mods/Foo/Foo.psd1": "@{}", "config/app.json": "{}",
    "db/schema.sql": "select 1", "db/seed.sql": "select 2",
    "src/App/App.csproj": "<Project/>", "src/App/Web.config": "<configuration/>", "App.sln": "x",
    "azure-pipelines.yml": f'''trigger: [main]
variables:
  sqlPassword: {SECRET}
steps:
- task: VSBuild@1
  inputs:
    solution: '**/*.sln'
    msbuildArgs: '/p:Password={SECRET}'
- task: DotNetCoreCLI@2
  inputs:
    command: build
    projects: 'src/App/App.csproj'
- task: PowerShell@2
  inputs:
    filePath: build/deploy.ps1
- script: sqlcmd -S . -U sa -P {SECRET} -i $(Build.SourcesDirectory)/db/schema.sql
  displayName: db
  workingDirectory: db
- template: templates/build.yml
- template: templates/missing.yml
- template: shared.yml@other
''',
    "templates/build.yml": "parameters: []\nsteps:\n- script: ./build/deploy.ps1\n",
    ".github/workflows/ci.yml": f'''name: CI
on: [push]
env:
  API_TOKEN: {SECRET}
jobs:
  b:
    runs-on: windows-latest
    steps:
      - uses: actions/checkout@v4
      - uses: ./.github/actions/setup
      - uses: ./.github/workflows/other.yml
      - name: build
        working-directory: src/App
        run: |
          dotnet build App.csproj
          ./../../build/deploy.ps1
      - run: nuget restore $GITHUB_WORKSPACE/App.sln
      - run: echo ${{{{ secrets.DEPLOY_KEY }}}} > key.txt && msbuild ${{{{ env.OUT }}}}/x.sln
''',
    ".github/actions/setup/action.yml": "runs:\n  using: composite\n  steps:\n    - run: ./build/prep.bat\n      shell: cmd\n",
    ".github/workflows/dflt.yml": "on: push\ndefaults:\n  run:\n    working-directory: src/App\njobs:\n  j:\n    runs-on: x\n    steps:\n      - run: dotnet build App.csproj\n",
    ".github/workflows/other.yml": "on: workflow_call\njobs:\n  j:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n",
    "azd/azure.yaml": "name: x\nhooks:\n  postprovision:\n    windows:\n      shell: pwsh\n      run: ./scripts/post.ps1\n",
    "azd/scripts/post.ps1": "# hook",
    "docker-compose.yml": "services:\n  web:\n    image: x\n    command: run.sh\n",
    ".github/dependabot.yml": "version: 2\nupdates: []\n",
    "broken.yml": "a: [1, 2\nb: {",
}


@pytest.fixture(scope="module")
def res(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("pipe")
    return run_adapter("pipeline", write_repo(tmp / "repo", FILES), tmp / "out", project_build_first=True)


def test_script_and_pipeline_nodes(res):
    assert res.node(S + "build/ci.bat")["props"] == {"name": "ci.bat", "path": "build/ci.bat", "kind": "batch"}
    assert res.node(S + "build/deploy.ps1")["props"]["kind"] == "powershell"
    assert res.node(PL + "azure-pipelines.yml")["props"]["system"] == "azure-pipelines"
    assert res.node(PL + ".github/workflows/ci.yml")["props"]["system"] == "github-actions"
    assert res.node(PL + ".github/actions/setup/action.yml")["props"]["system"] == "github-action"
    assert res.node(PL + "templates/build.yml")["props"]["system"] == "azure-pipelines"
    assert not any(n["id"].endswith(("docker-compose.yml", "dependabot.yml")) for n in res.nodes)
    assert res.stats["yaml_not_pipeline"] == 2


def test_batch_script_edges(res):
    ci = S + "build/ci.bat"
    assert {("CALLS", ci, S + "build/prep.bat"), ("CALLS", ci, S + "build/deploy.ps1"),
            ("DEPENDS_ON", ci, "project:r/src/App/App.csproj"), ("DEPENDS_ON", ci, "solution:r/App.sln"),       # project-build ran: Solution and Project nodes
            ("DEPENDS_ON", ci, F + "db/schema.sql"), ("DEPENDS_ON", ci, F + "db/seed.sql"), ("DEPENDS_ON", ci, F + "src/App/Web.config")} <= res.edge_set()
    e = res.edge("DEPENDS_ON", ci, F + "db/seed.sql")
    assert e["evidence"]["line"] == 9 and e["evidence_class"] == "regex"          # the continued line that holds the file name
    assert res.edge("CALLS", ci, S + "build/prep.bat")["confidence"] == 0.9
    assert not any(e["from"] == ci and e["to"].endswith("ignored.bat") for e in res.edges)


def test_powershell_script_edges(res):
    d = S + "build/deploy.ps1"
    assert {("IMPORTS", d, S + "build/lib/common.ps1"), ("IMPORTS", d, S + "build/lib/common2.ps1"), ("IMPORTS", d, F + "mods/Foo/Foo.psd1"),
            ("DEPENDS_ON", d, F + "db/seed.sql"), ("CONFIGURED_BY", d, F + "config/app.json"), ("DEPENDS_ON", d, F + "src/App/Web.config")} <= res.edge_set()
    assert not any(e["rel"] == "CONFIGURED_BY" and e["to"].endswith("Web.config") for e in res.edges)      # copying a file is not reading its configuration
    assert not any(e["from"] == d and e["to"].endswith("blocked.ps1") for e in res.edges)         # block comment
    k = res.kinds()
    assert ("unexpanded_variable", "$root\\gen.ps1") in k and ("missing_file", "./missing.ps1") in k
    assert ("outside_repository", "C:\\inetpub\\") not in k                                         # not a wanted extension at all


def test_azure_pipeline_edges(res):
    az = PL + "azure-pipelines.yml"
    assert ("DEPENDS_ON", az, "solution:r/App.sln") in res.edge_set()                               # solution: '**/*.sln' (a literal glob)
    assert res.edge("DEPENDS_ON", az, "solution:r/App.sln")["confidence"] == 0.7
    assert ("DEPENDS_ON", az, "project:r/src/App/App.csproj") in res.edge_set() and res.edge("DEPENDS_ON", az, "project:r/src/App/App.csproj")["evidence_class"] == "config"
    assert ("CALLS", az, S + "build/deploy.ps1") in res.edge_set()                                  # PowerShell@2 filePath
    assert ("DEPENDS_ON", az, F + "db/schema.sql") in res.edge_set()                                # $(Build.SourcesDirectory) is the repository root
    assert ("CALLS", az, PL + "templates/build.yml") in res.edge_set()
    assert ("CALLS", PL + "templates/build.yml", S + "build/deploy.ps1") in res.edge_set()
    assert ("missing_file", "templates/missing.yml") in res.kinds()
    assert res.stats["templates_external"] == 1                                                     # shared.yml@other lives in another repository


def test_github_workflow_edges(res):
    gh = PL + ".github/workflows/ci.yml"
    assert ("CALLS", gh, PL + ".github/actions/setup/action.yml") in res.edge_set()
    assert ("CALLS", gh, PL + ".github/workflows/other.yml") in res.edge_set()
    assert ("DEPENDS_ON", gh, "project:r/src/App/App.csproj") in res.edge_set()                     # working-directory: src/App
    assert ("CALLS", gh, S + "build/deploy.ps1") in res.edge_set()                                  # ./../../build/deploy.ps1 from src/App
    assert ("DEPENDS_ON", gh, "solution:r/App.sln") in res.edge_set()                               # $GITHUB_WORKSPACE
    assert ("CALLS", PL + ".github/actions/setup/action.yml", S + "build/prep.bat") in res.edge_set()
    assert res.stats["uses_external"] == 1
    assert ("unexpanded_variable", "${{ env.OUT }}/x.sln") in res.kinds() and ("CONFIGURED_BY", gh, F + "x") not in res.edge_set()


def test_azure_developer_cli_hooks_run_from_the_directory_of_azure_yaml(res):
    assert res.node(PL + "azd/azure.yaml")["props"]["system"] == "azure-developer-cli"
    assert ("CALLS", PL + "azd/azure.yaml", S + "azd/scripts/post.ps1") in res.edge_set()


def test_github_default_working_directory(res):
    assert ("DEPENDS_ON", PL + ".github/workflows/dflt.yml", "project:r/src/App/App.csproj") in res.edge_set()


def test_every_edge_has_class_confidence_file_and_line(res):
    for e in res.edges:
        if e["rel"] == "CONTAINS":
            continue
        assert e["evidence_class"] in ("regex", "config") and 0 < e["confidence"] <= 1
        assert e["evidence"]["file"].startswith("r/") and e["evidence"]["line"] >= 1


def test_the_cited_line_holds_the_file_name(res):
    """Mechanical audit: for every edge the adapter cites a source line, and that line contains the referenced file's name."""
    import os
    for e in res.edges:
        if e["rel"] == "CONTAINS" or e["evidence"]["file"].endswith(".csproj"):
            continue
        path = e["evidence"]["file"].split("/", 1)[1]
        src = FILES[path]
        line = src.replace("\r\n", "\n").split("\n")[e["evidence"]["line"] - 1]
        target = e["to"].split(":", 1)[1].split("/", 1)[1]
        name = os.path.basename(target)
        if "uses:" in line:                                              # a local action is a directory: the line names it, the file is its action.yml
            name = os.path.basename(os.path.dirname(target))
        glob_edge = e["confidence"] == 0.7
        assert glob_edge or name.lower() in line.lower() or "$GITHUB_WORKSPACE" in line, (e["from"], e["to"], line)


def test_planted_secrets_never_reach_any_output_file(res):
    blob = "".join(p.read_text(encoding="utf-8") for p in res.out.iterdir() if p.is_file())
    assert SECRET not in blob and "hunter2" not in blob and "DEPLOY_KEY" not in blob


def test_malformed_yaml_is_an_error_record_without_the_text(res):
    errs = [e for e in res.errors if e["file"] == "r/broken.yml"]
    assert len(errs) == 1 and errs[0]["message"].startswith("not parsed: ") and "[1, 2" not in errs[0]["message"]


def test_output_is_deterministic(tmp_path):
    repo = write_repo(tmp_path / "repo", FILES)
    a = run_adapter("pipeline", repo, tmp_path / "o1", project_build_first=True)
    b = run_adapter("pipeline", repo, tmp_path / "o2", project_build_first=True)
    for n in ("nodes", "edges", "unresolved", "errors"):
        assert (a.out / f"{n}.jsonl").read_bytes() == (b.out / f"{n}.jsonl").read_bytes()


def test_solution_and_project_targets_use_their_own_nodes(res):
    # with project-build output the targets are Solution / Project nodes, without it they are Files
    targets = {e["to"] for e in res.edges if e["rel"] == "DEPENDS_ON"}
    assert "solution:r/App.sln" in targets and "project:r/src/App/App.csproj" in targets


def test_without_project_build_targets_are_files(tmp_path):
    r = run_adapter("pipeline", write_repo(tmp_path / "repo", FILES), tmp_path / "out")
    targets = {e["to"] for e in r.edges if e["rel"] == "DEPENDS_ON"}
    assert F + "App.sln" in targets and "solution:r/App.sln" not in targets


# ---------------------------------------------------------------- robustness
def test_hostile_input(tmp_path):
    files = {
        "h/bomb.yml": "a: &a [x, x, x, x, x, x, x, x, x, x]\n" + "".join(f"b{i}: &b{i} [*a, *a, *a, *a, *a, *a, *a, *a, *a, *a]\n" if i == 0 else f"b{i}: &b{i} [*b{i - 1}, *b{i - 1}, *b{i - 1}, *b{i - 1}, *b{i - 1}, *b{i - 1}, *b{i - 1}, *b{i - 1}, *b{i - 1}]\n" for i in range(30)),
        "h/deep.yml": "[" * 20000 + "]" * 20000,
        "h/tab.yml": "a:\n\t- b",
        "h/ctrl.yml": "a: \x07\x00",
        "h/cycle.yml": "a: &x [*x]",
        "h/long.bat": "call x.bat " * 50000 + "\n" + "&" * 100000,
        "h/long.ps1": "$a = " + "'" * 100001 + "\n" + ". x.ps1;" * 20000,
        "h/x.bat": "",
        "h/empty.yml": "", "h/empty.ps1": "",
    }
    t0 = time.time()
    r = run_adapter("pipeline", write_repo(tmp_path / "repo", files), tmp_path / "out")
    assert time.time() - t0 < 60
    assert r.stats["nodes"] >= 2


def test_encodings_and_line_endings(tmp_path):
    files = {
        "d/a.bat": b"\xef\xbb\xbf@echo off\r\ncall b.bat\r\n",
        "d/b.bat": "",
        "d/c.ps1": ". .\\d.ps1\r\n".encode("cp1252"),
        "d/d.ps1": b"# caf\xe9\n",
        "d/e.cmd": b"call b.bat\rcall d.bat\r",
        "d/p.yml": b"\xef\xbb\xbfsteps:\r\n- script: ./d/b.bat\r\n  displayName: x\r\n- script: ./d/a.bat\r\n",
    }
    r = run_adapter("pipeline", write_repo(tmp_path / "repo", files), tmp_path / "out")
    assert r.errors == []
    assert {("CALLS", S + "d/a.bat", S + "d/b.bat"), ("IMPORTS", S + "d/c.ps1", S + "d/d.ps1"), ("CALLS", S + "d/e.cmd", S + "d/b.bat"),
            ("CALLS", PL + "d/p.yml", S + "d/b.bat"), ("CALLS", PL + "d/p.yml", S + "d/a.bat")} <= r.edge_set()
    assert r.edge("CALLS", S + "d/a.bat", S + "d/b.bat")["evidence"]["line"] == 2
    assert r.edge("CALLS", PL + "d/p.yml", S + "d/a.bat")["evidence"]["line"] == 4


def test_vendor_scripts_are_not_read(tmp_path):
    files = {"node_modules/.bin/tool.cmd": "call ../x/y.cmd", "node_modules/x/y.cmd": "", "src/a.bat": "call b.bat", "src/b.bat": ""}
    r = run_adapter("pipeline", write_repo(tmp_path / "repo", files), tmp_path / "out")
    assert {n["id"] for n in r.nodes if n["label"] == "ScriptFile"} == {S + "src/a.bat", S + "src/b.bat"} and r.stats["vendor_files_skipped"] == 2
