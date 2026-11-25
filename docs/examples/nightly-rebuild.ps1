# Nightly full rebuild of the code graph (Windows; see docs/scheduled-rebuilds.md). NOT RUN ON WINDOWS by the author of this file:
# the logic mirrors nightly-rebuild.sh, which is tested; try it by hand once before you schedule it.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File nightly-rebuild.ps1 -Config C:\graph\config.json [-Downstream C:\graph\publish.cmd]
#
# 1. refuses to run twice at the same time (a named mutex);
# 2. rebuilds into output.dir: the previous database keeps being served until the new one is complete and verified, and a failed
#    build leaves it untouched (this script then exits with the build's exit code, 1);
# 3. compares the database content hash before and after: when it is the same, -Downstream is not run.
param(
    [Parameter(Mandatory = $true)][string]$Config,
    [string]$Downstream = "",
    [string]$LegacyGraph = "legacy-graph"
)
# Continue, not Stop: a native command that writes to stderr (status does, when nothing was built yet) must not abort the script.
$ErrorActionPreference = "Continue"

$mutex = New-Object System.Threading.Mutex($false, "Global\legacy-graph-nightly")
if (-not $mutex.WaitOne(0)) {
    Write-Host "another nightly rebuild is running: nothing done"
    exit 0
}

function Get-GraphHash {
    # `status` exits with 2 when there is no complete build yet (the first night): the hash is then empty.
    $lines = & $LegacyGraph status --config $Config 2>$null
    if ($LASTEXITCODE -ne 0) { return "" }
    foreach ($line in $lines) {
        if ($line.StartsWith("content_hash: ")) { return $line.Substring("content_hash: ".Length).Trim() }
    }
    return ""
}

try {
    $before = Get-GraphHash
    & $LegacyGraph build --config $Config
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $after = Get-GraphHash

    if ($before -ne "" -and $before -eq $after) {
        Write-Host "the graph did not change ($after): skipping downstream work"
        exit 0
    }
    Write-Host "the graph changed: $before -> $after"
    if ($Downstream -ne "") {
        & $Downstream
        exit $LASTEXITCODE
    }
}
finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
