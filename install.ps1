param(
    [string]$Locale = "zh-CN",
    [int]$Port = 18769,
    [string]$LsBinary = "",
    [switch]$Yes,
    [switch]$Plan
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

$SubCmd = if ($Plan) { "plan" } else { "install" }
$ArgsList = @("$ScriptDir\antigravity-cn.py", $SubCmd, "--locale", $Locale, "--port", "$Port")
if ($LsBinary) {
    $ArgsList += @("--ls-binary", $LsBinary)
}
if ($Yes -and -not $Plan) {
    $ArgsList += "--yes"
}

& $PyCmd.Source @ArgsList
exit $LASTEXITCODE
