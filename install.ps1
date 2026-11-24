<#
.SYNOPSIS
  Windows bootstrap for legacy-graph: makes sure Python 3.10+ is present, then runs install.py.

.DESCRIPTION
  .\install.ps1                  check Python 3.10+, then run install.py (creates .venv, installs the production dependencies)
  .\install.ps1 -Check           only report what is present and what is missing; changes nothing
  .\install.ps1 -Yes             do not ask before installing missing software with winget
  .\install.ps1 -WithCodegraph   also make sure Node.js is present and install the pinned codegraph
  .\install.ps1 -WithAntlr       also make sure Java is present and install the pinned ANTLR tool
  .\install.ps1 -WithTsqlParser  also install sqlfluff (optional T-SQL parser; two MPL-2.0 dependencies)
  .\install.ps1 -Dev             also install the development and test requirements (requirements-dev.txt)
  .\install.ps1 -DryRun          print the steps install.py would run
  .\install.ps1 -Python PATH     use this Python interpreter;  -Venv PATH  use this virtual environment directory

  If PowerShell refuses to run the script: powershell -ExecutionPolicy Bypass -File .\install.ps1
  Missing software (Python, Node.js, Java) is installed with winget only after you confirm.
#>
[CmdletBinding()]
param(
    [switch]$Check,
    [switch]$Yes,
    [switch]$Dev,
    [switch]$WithCodegraph,
    [switch]$WithAntlr,
    [switch]$WithTsqlParser,
    [switch]$DryRun,
    [string]$Python = "",
    [string]$Venv = ""
)

$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path

function Say([string]$Message) { Write-Host $Message }

# Run a native command quietly and return its exit code (never throws on stderr output, also in Windows PowerShell 5.1).
function Invoke-Quiet {
    param([string]$Exe, [string[]]$Arguments = @())
    $old = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @Arguments *> $null
        return $LASTEXITCODE
    } catch {
        return 1
    } finally {
        $ErrorActionPreference = $old
    }
}

$PyCheck = "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"

function Test-PythonOk([string]$Exe, [string[]]$Prefix) {
    return ((Invoke-Quiet $Exe ($Prefix + @("-c", $PyCheck))) -eq 0)
}

# Returns the command (executable followed by its fixed arguments) of a Python 3.10+, or $null.
function Find-Python {
    if ($Python) {
        if (Test-PythonOk $Python @()) { return ,@($Python) }
        return $null
    }
    $candidates = @(@("py", "-3.13"), @("py", "-3.12"), @("py", "-3.11"), @("py", "-3.10"), @("python3"), @("python"))
    foreach ($c in $candidates) {
        $exe = $c[0]
        $prefix = @()
        if ($c.Count -gt 1) { $prefix = $c[1..($c.Count - 1)] }
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        if (Test-PythonOk $exe $prefix) { return ,(@($exe) + $prefix) }     # the Microsoft Store 'python' stub fails the check
    }
    # PATH is not refreshed in this session after winget installs Python: look in the default per-user location
    $dirs = Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*" -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
    foreach ($d in $dirs) {
        $exe = Join-Path $d.FullName "python.exe"
        if ((Test-Path $exe) -and (Test-PythonOk $exe @())) { return ,@($exe) }
    }
    return $null
}

function Test-NodeOk {
    if (-not (Get-Command node -ErrorAction SilentlyContinue) -or -not (Get-Command npm -ErrorAction SilentlyContinue)) { return $false }
    return ((Invoke-Quiet "node" @("-e", "process.exit(parseInt(process.versions.node, 10) >= 18 ? 0 : 1)")) -eq 0)
}

function Test-JavaOk {
    if (-not (Get-Command java -ErrorAction SilentlyContinue)) { return $false }
    return ((Invoke-Quiet "java" @("-version")) -eq 0)
}

function Update-SessionPath {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machine;$user"
}

$WingetIds = @{ python = "Python.Python.3.12"; node = "OpenJS.NodeJS.LTS"; java = "EclipseAdoptium.Temurin.17.JRE" }
$Pages = @{ python = "https://www.python.org/downloads/"; node = "https://nodejs.org/"; java = "https://adoptium.net/" }

function Confirm-Action([string]$Prompt) {
    if ($Yes) { return $true }
    if ([Environment]::UserInteractive -and -not [Console]::IsInputRedirected) {
        $answer = Read-Host "$Prompt [y/N]"
        return ($answer -match '^(y|yes)$')
    }
    Say "(not interactive: re-run with -Yes to allow this)"
    return $false
}

# Install with winget after confirmation. Returns $true if winget ran successfully.
function Install-System([string]$Kind, [string]$Name) {
    $id = $WingetIds[$Kind]
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Say "  winget is not available. Install $Name yourself: $($Pages[$Kind])"
        return $false
    }
    $cmd = "winget install --id $id -e --accept-package-agreements --accept-source-agreements"
    if ($Check) { Say "  Would install $Name with: $cmd"; return $false }
    if (-not (Confirm-Action "Install $Name now with: $cmd ?")) {
        Say "  Skipped. Install $Name yourself ($($Pages[$Kind])) and run this script again."
        return $false
    }
    & winget install --id $id -e --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) { Say "  winget failed (exit code $LASTEXITCODE)"; return $false }
    Update-SessionPath
    return $true
}

$missing = $false
Say "Checking prerequisites..."

$py = Find-Python
if (-not $py) {
    Say "  Python 3.10 or newer: NOT FOUND"
    if (Install-System "python" "Python 3.12") { $py = Find-Python }
    if (-not $py) { $missing = $true }
}
# fixed leading arguments of the Python command, e.g. "-3.12" for the `py` launcher
$prefix = @()
if ($py -and $py.Count -gt 1) { $prefix = $py[1..($py.Count - 1)] }
if ($py) {
    $ver = & $py[0] @prefix -c "import sys; print(sys.version.split()[0])"
    Say "  Python: $($py -join ' ') ($ver)"
}

if ($WithCodegraph) {
    if (Test-NodeOk) { Say "  Node.js: $(node --version) with npm $(npm --version)" }
    else {
        Say "  Node.js 18+ and npm: NOT FOUND (needed for -WithCodegraph)"
        if (-not ((Install-System "node" "Node.js LTS") -and (Test-NodeOk))) { $missing = $true }
    }
}
if ($WithAntlr) {
    if (Test-JavaOk) { Say "  Java: found" }
    else {
        Say "  Java 11+: NOT FOUND (needed for -WithAntlr)"
        if (-not ((Install-System "java" "Java 17 (Temurin JRE)") -and (Test-JavaOk))) { $missing = $true }
    }
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Say "  git: not found (only needed to clone repositories and record commit ids)" }

if ($missing) {
    Say ""
    Say "Some prerequisites are missing; nothing was installed by install.py."
    exit 2
}

$forward = @()
if ($Check) { $forward += "--check" }
if ($DryRun) { $forward += "--dry-run" }
if ($Dev) { $forward += "--dev" }
if ($WithCodegraph) { $forward += "--with-codegraph" }
if ($WithAntlr) { $forward += "--with-antlr" }
if ($WithTsqlParser) { $forward += "--with-tsql-parser" }
if ($Venv) { $forward += @("--venv", $Venv) }

& $py[0] @prefix (Join-Path $Here "install.py") @forward
exit $LASTEXITCODE
