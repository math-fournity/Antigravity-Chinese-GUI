param(
    [switch]$Purge,
    [switch]$Yes
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

$PyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PyCmd) {
    $PyCmd = Get-Command py -ErrorAction SilentlyContinue
}
if (-not $PyCmd) {
    Write-Error "[antigravity-cn] Python 3.9+ is required."
    exit 1
}

$ArgsList = @("$ScriptDir\antigravity-cn.py", "uninstall")
if ($Purge) {
    $ArgsList += "--purge"
}
if ($Yes) {
    $ArgsList += "--yes"
}

& $PyCmd.Source @ArgsList
exit $LASTEXITCODE
