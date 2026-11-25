"""Command lines in batch files, PowerShell scripts and the `run:` / `script:` steps of CI files: which repository files do they name, and how.

Nothing is executed or expanded. A line is split into commands (`&&`, `||`, `|`, `;`), each command into words (quotes respected, backslashes kept),
and the words are read by the tool they follow:

    call / start / & / . / powershell -File / cmd /c / bash / python / node / Invoke-Pester   the script words are CALLED (a dot or `Import-Module` IMPORTS)
    msbuild / dotnet / nuget / devenv / vstest / sqlcmd / Invoke-Sqlcmd / sqlpackage / bcp     the file words are DEPENDED ON (`sqlcmd -i x.sql`, `msbuild a.sln`)
    xcopy / robocopy / copy / Copy-Item / move                                                 the first path word (the source) is DEPENDED ON
    Get-Content / type / Import-Clixml / Import-PowerShellDataFile                             the file words are the CONFIGURATION that is read
    anything else                                                                              nothing, except a bare script name as the command itself (`build.bat`)

Only words that end in a build-relevant extension count, so `echo README` or `-Configuration Release` never become references. A word built from a
variable (`$root\\x.ps1`, `%OUT%\\a.sln`, `$(Build.X)/y.sql`) is reported as `unexpanded_variable`; it is not expanded. Text that could be a secret
(`Password=...`, `token`, a `user:password@` URL) is dropped from every word before anything is stored.
"""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass

SCRIPT_EXT = {".ps1", ".psm1", ".bat", ".cmd", ".sh", ".py", ".vbs", ".js"}
CONFIG_EXT = {".config", ".json", ".xml", ".yml", ".yaml", ".psd1", ".runsettings", ".props", ".targets", ".nuspec", ".pubxml", ".publishxml", ".ini", ".settings"}
BUILD_EXT = {".sln", ".csproj", ".vbproj", ".fsproj", ".vcxproj", ".sqlproj", ".vbp", ".vbg", ".proj", ".dacpac", ".sql", ".dtsx", ".nupkg"}
WANTED_EXT = SCRIPT_EXT | CONFIG_EXT | BUILD_EXT

BUILD_TOOLS = {"msbuild", "xbuild", "dotnet", "nuget", "devenv", "vstest.console", "mstest", "nant", "cake", "paket", "ant", "mvn", "gradle", "choco", "dotnet-ef"}
SQL_TOOLS = {"sqlcmd", "osql", "isql", "invoke-sqlcmd", "sqlpackage", "bcp"}
COPY_TOOLS = {"xcopy", "robocopy", "copy", "move", "copy-item", "move-item", "cp", "mv"}
READ_TOOLS = {"get-content", "gc", "cat", "type", "import-clixml", "import-csv", "import-powershelldatafile", "select-xml", "convertfrom-json"}
CALL_TOOLS = {"call", "start", "&", "powershell", "pwsh", "cmd", "bash", "sh", "python", "python3", "node", "cscript", "wscript", "invoke-pester", "start-process",
              "invoke-command", "invoke-psake", "invoke-build"}
IMPORT_TOOLS = {"import-module", "ipmo", "."}
_SEPARATORS = {"&&", "||", "|", ";", "&"}
_SECRETISH = re.compile(r"(?i)(password|passwd|pwd|secret|token|apikey|api[_-]?key|accesskey|access[_-]?key|credential|://[^/\s]*:[^/@\s]*@)")
_VAR = re.compile(r"\$\(|\$\{|\$[A-Za-z_{(]|%[A-Za-z_][^%\s]*%|%\d|\{\{|\$env:")
MAX_TOKENS = 400
MAX_TOKEN_LEN = 300


@dataclass(frozen=True)
class CmdRef:
    kind: str          # call | import | build | read | copy | depends
    token: str         # the word as written (variables left in)
    tool: str          # the command it followed (lower case)


def strip_comment(line: str, flavor: str = "any") -> str:
    """Drop a trailing comment (`# ...` in shells and PowerShell, `rem ...` and `::` in batch) that is not inside quotes."""
    s = line.lstrip()
    low = s.lower()
    if low.startswith(("rem ", "rem\t", "@rem ", "::")) or low in ("rem", "@rem"):
        return ""
    q = None
    for i, ch in enumerate(line):
        if q:
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()) and flavor != "bat":
            return line[:i]
    return line


def tokenize(line: str) -> list[str]:
    """Words of a command line: whitespace-separated, quotes removed, backslashes kept. Separators are words of their own."""
    out: list[str] = []
    cur: list[str] = []
    q = None
    started = False
    i = 0
    while i < len(line) and len(out) < MAX_TOKENS:
        ch = line[i]
        if q:
            if ch == q:
                q = None
            else:
                cur.append(ch)
        elif ch in "\"'":
            q, started = ch, True
        elif ch.isspace():
            if started or cur:
                out.append("".join(cur))
                cur, started = [], False
        elif ch in ";|&" and not cur and not started:
            j = i
            while j < len(line) and line[j] in ";|&" and j - i < 2:
                j += 1
            out.append(line[i:j])
            i = j
            continue
        elif ch in ";|" and cur:
            out.append("".join(cur))
            cur, started = [], False
            continue
        else:
            cur.append(ch)
        i += 1
    if started or cur:
        out.append("".join(cur))
    return out


def _commands(tokens: list[str]) -> list[list[str]]:
    out: list[list[str]] = [[]]
    for i, t in enumerate(tokens):
        if t in _SEPARATORS and not (t == "&" and not out[-1]):
            out.append([])
        elif t.endswith(";") and len(t) > 1:
            out[-1].append(t[:-1])
            out.append([])
        else:
            out[-1].append(t)
    return [c for c in out if c]


def _clean(word: str) -> str:
    return word.strip().strip("()").strip().rstrip(",")


def _tool_name(word: str) -> str:
    w = _clean(word).replace("\\", "/")
    base = posixpath.basename(w).lower()
    for suffix in (".exe", ".com"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    return base


def ext_of(word: str) -> str:
    w = re.split(r"[?#]", word, maxsplit=1)[0] if "://" not in word else word
    return posixpath.splitext(w.replace("\\", "/").rstrip("/"))[1].lower()


def is_path_word(word: str) -> bool:
    """A word that names a file we care about: a wanted extension, and no text that looks like a secret or a URL."""
    if not word or len(word) > MAX_TOKEN_LEN or word.startswith("-"):
        return False
    if word.startswith("/") and not _looks_rooted(word):
        return False
    if "://" in word or _SECRETISH.search(word) or "=" in word or _VAR.search(word) or re.search(r"[()\[\]<>|*]", word) and not re.search(r"[*]", word):
        return False
    if ":" in word and not re.match(r"^[A-Za-z]:[\\/]", word):
        return False
    if re.search(r"\s", word) and not _spaced_path(word):
        return False
    return ext_of(word) in WANTED_EXT


def _spaced_path(word: str) -> bool:
    """A word with spaces is a path only when it has directory separators and few spaces (`C:\\Program Files\\x.bat`); a sentence that ends in `x.cmd` is not."""
    return ("/" in word or "\\" in word) and len(word.split()) <= 4 and not re.search(r"\s(?:is|are|was|not|the|to|in|of|after|before|failed)\s", word)


def _looks_rooted(word: str) -> bool:
    """`/src/x.sln` (a path) as opposed to `/t:Build` or `/p:X=1` (switches)."""
    return word.startswith("/") and ":" not in word and "=" not in word and word.count("/") >= 1 and ext_of(word) != ""


def is_variable_path(word: str) -> bool:
    """A path with a variable in it (`$root\\x.ps1`, `$(Out)/a.sql`): it needs a separator (`$result.Cmd` is a property) and no call syntax (`$wc.Download($u/x.ps1`)."""
    if not _VAR.search(word) or _SECRETISH.search(word) or len(word) > MAX_TOKEN_LEN or "/" not in word and "\\" not in word:
        return False
    plain = re.sub(r"\$\{\{.*?\}\}", "X", word)                  # a GitHub expression may hold spaces
    if re.search(r"\s", plain) or re.search(r"\w\(", plain) or re.search(r"\$\([^)]*\)\)", plain):
        return False
    return ext_of(re.sub(r"[%$]\{?[^\\/\s]*\}?", "", plain)) in WANTED_EXT


ASSIGNED = "\x02"          # preprocess() marks a line whose command was the value of an assignment: a path in it is used, not run
ROOT = "@ROOT@"            # stands for the repository-relative directory of the script itself after preprocess(); the resolver treats it as an anchor
_JOIN = re.compile(r"""\(?\s*Join-Path\s+(?:-Path\s+)?("[^"]*"|'[^']*'|[^\s)"']+)\s+(?:-ChildPath\s+)?("[^"]*"|'[^']*'|[^\s)"']+)\s*\)?""", re.I)


def preprocess(line: str, script_dir: str, flavor: str) -> str:
    """The script's own directory (`$PSScriptRoot`, `%~dp0`) becomes an anchor, and `Join-Path a b` of two literals becomes the path `a/b`."""
    here = f"{ROOT}/{script_dir}".rstrip("/")
    line = re.sub(r"\$\{?PSScriptRoot\}?", lambda m: here, line, flags=re.I)
    line = re.sub(r"%~dp0\\?", lambda m: here + "/", line)
    line = re.sub(r"\$\{\{.*?\}\}", lambda m: m.group(0).replace(" ", "\x01"), line)       # a GitHub expression is one word
    if flavor == "ps":
        stripped = re.sub(r"^\s*(?:\[[\w.]+\]\s*)?\$[\w:.{}]+\s*[+\-*]?=\s*", "", line)           # `$cfg = Get-Content x`: the command is what follows
        if stripped != line:
            line = ASSIGNED + stripped
        line = re.sub(r"(?:(?<=\s)|^)[{}](?=\s|$)", " ; ", line)                         # `if (...) { . x.ps1 }`: the braces end a command
    if "join-path" in line.lower():
        def join(m: re.Match) -> str:
            a, b = m.group(1).strip("\"'"), m.group(2).strip("\"'")
            return '"' + a.rstrip("/\\") + "/" + b.lstrip("/\\") + '"'
        line = _JOIN.sub(join, line)
    return line


def extract(line: str, flavor: str = "any") -> list[CmdRef]:
    """Every reference to a repository-file-like word in one logical command line."""
    assigned = line.startswith(ASSIGNED)
    line = strip_comment(line[1:] if assigned else line, flavor)
    if not line.strip():
        return []
    # PowerShell runs a bare script path but not a string: `"x.ps1"` alone, an element of a list, or the value of `$p = Join-Path ...` only names a file
    weak = flavor == "ps" and (assigned or line.lstrip()[:1] in ("\"", "'"))
    out: list[CmdRef] = []
    for words in _commands(tokenize(line)):
        for ref in _read_command([w.replace("\x01", " ") for w in words]):
            if weak and ref.tool == "run":
                if ref.token.startswith(ROOT) or "/" in ref.token or "\\" in ref.token:
                    ref = CmdRef("depends", ref.token, "path")
                else:
                    continue                                               # a bare file name in a list says nothing about use
            out.append(ref)
    return out


def _read_command(words: list[str]) -> list[CmdRef]:
    first = words[0]
    if len(words) > 1 and words[1] in ("=", "+=", "-=", "=="):         # `Cmd = $x.Cmd`: an assignment, not a command named Cmd
        return []
    tool = "." if first == "." else "&" if first == "&" else _tool_name(first)
    rest = words[1:]
    refs: list[CmdRef] = []
    skip_cmd = {"echo", "write-host", "write-output", "write-error", "write-warning", "write-verbose", "set", "setlocal", "rem", "if", "for", "goto", "exit", "cd",
                "pushd", "popd", "mkdir", "md", "rmdir", "rd", "del", "erase", "remove-item", "new-item", "set-location", "test-path", "set-content", "out-file", "add-content"}
    if tool in skip_cmd:
        if tool in ("if", "for"):                                    # `if exist x.bat call x.bat`: look at the command that follows the condition
            for i, w in enumerate(rest):
                if _tool_name(w) in CALL_TOOLS | BUILD_TOOLS | SQL_TOOLS | COPY_TOOLS | IMPORT_TOOLS | READ_TOOLS:
                    return _read_command(rest[i:])
        return []
    if tool in ("join-path",):
        return []
    if tool in CALL_TOOLS or tool in ("&", "."):
        rest = _drop_launcher_args(tool, rest)
        kind = "import" if tool == "." else "call"
        for w in rest:
            w = _clean(w)
            if w.startswith(("-", "/")) and not _looks_rooted(w):
                continue
            if _is_wanted(w):
                refs.append(CmdRef(kind, w, tool))
                if tool in ("&", ".", "call"):
                    break
        return refs
    if tool in IMPORT_TOOLS:
        return [CmdRef("import", _clean(w), tool) for w in rest if _is_wanted(_clean(w)) and ext_of(_clean(w)) in (".psm1", ".psd1", ".ps1")][:3]
    if tool in BUILD_TOOLS or tool in SQL_TOOLS:
        for w in rest:
            for part in _split_list(_clean(w)):
                if _is_wanted(part):
                    refs.append(CmdRef("build", part, tool))
        return refs
    if tool in COPY_TOOLS:
        for w in rest:
            w = _clean(w)
            if w.startswith(("-", "/")) and not _looks_rooted(w):
                continue
            if _is_wanted(w) or "\\" in w or "/" in w or "." in w:
                if _is_wanted(w):
                    refs.append(CmdRef("copy", w, tool))
                break                                                 # the first path word is the source; the rest is the destination or a filter
        return refs
    if tool in READ_TOOLS:
        for w in rest:
            w = _clean(w)
            if _is_wanted(w):
                refs.append(CmdRef("read", w, tool))
        return refs
    if _is_wanted(_clean(first)) and ext_of(_clean(first)) in SCRIPT_EXT:        # a bare script as the command: `build.bat`, `.\\tools\\x.ps1`
        return [CmdRef("call", _clean(first), "run")]
    return []


def _is_wanted(word: str) -> bool:
    return is_path_word(word) or is_variable_path(word)


def _split_list(word: str) -> list[str]:
    return [p for p in word.split(",") if p] if "," in word and "://" not in word else [word]


def _drop_launcher_args(tool: str, rest: list[str]) -> list[str]:
    """`powershell -NoProfile -File x.ps1`, `cmd /c call x.bat`, `start "" /wait x.bat`: leave the words that can be a target."""
    if tool in ("cmd",):
        for i, w in enumerate(rest):
            if w.lower() in ("/c", "/k", "/r"):
                inner = rest[i + 1:]
                return _read_inner(inner)
        return rest
    if tool in ("powershell", "pwsh"):
        for i, w in enumerate(rest):
            if w.lower() in ("-command", "-c") and i + 1 < len(rest):
                return _read_inner(rest[i + 1:])
    return rest


def _read_inner(words: list[str]) -> list[str]:
    """The words of a nested command (`cmd /c "call x.bat"`): re-tokenize a single quoted word, drop a leading `call` or `&`."""
    if len(words) == 1 and " " in words[0]:
        words = tokenize(words[0])
    while words and words[0].lower() in ("call", "&", "."):
        words = words[1:]
    return words
