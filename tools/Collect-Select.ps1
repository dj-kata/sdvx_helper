[CmdletBinding()]
param(
    [ValidateSet('Manual','Down','All','ReviewNew')][string]$Mode = 'Manual',
    [ValidateRange(1,1000)][int]$Count = 2,
    [ValidateRange(1,999)][int]$Session = 1,
    [string]$Calibration,
    [string]$Variants,
    [string]$Out,
    [string]$Sender = 'Spout_OBS_Filter',
    [ValidateSet('auto','0','90','180','270')][string]$Rotate = 'auto',
    [switch]$FlipY,
    [int[]]$Region,
    [switch]$Reverse,
    [switch]$Once,
    [switch]$CaptureOnly,
    [switch]$ForceOnce,
    [switch]$Simulate,
    [switch]$DiagnoseStart,
    [switch]$ObserveDown,
    [switch]$DiagnoseOne,
    [switch]$CompareMovement,
    [switch]$CaptureMovementFrames,
    [switch]$CapturePassiveFrames,
    [string]$InputFile,
    [switch]$Screen,
    [string]$ReviewDir,
    [string]$Addon,
    [string]$Condition,
    [switch]$PrepareOnly,
    [switch]$CapturePassiveJackets
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Push-Location $repo
try {
    Write-Host "[START] Mode=$Mode Count=$Count Session=$Session Sender=$Sender"
    $lines = @(Get-Content -LiteralPath '.env' | Where-Object { $_ -match '^WUV=' })
    if ($lines.Count -ne 1) { throw 'Set exactly one WUV= line in .env (Windows uv path)' }
    $uv = ($lines[0] -split '=', 2)[1].Trim().Trim('"').Trim("'")
    if (-not $uv) { throw 'WUV is empty' }
    if (-not $Simulate -and -not $Calibration) { throw '-Calibration is required except with -Simulate' }
    $cli = @('--mode',$Mode,'--count',"$Count",'--session',"$Session",
             '--sender',$Sender,'--rotate',$Rotate)
    if ($Calibration) { $cli += @('--calibration',$Calibration) }
    if ($Variants) { $cli += @('--variants',$Variants) }
    if ($Out) { $cli += @('--out',$Out) }
    if ($InputFile) { $cli += @('--input',$InputFile) }
    if ($ReviewDir) { $cli += @('--review-dir',$ReviewDir) }
    if ($Addon) { $cli += @('--addon',$Addon) }
    if ($Condition) { $cli += @('--condition',$Condition) }
    if ($Region) {
        if ($Region.Count -ne 4) { throw 'Region requires X,Y,W,H' }
        $cli += '--region'
        foreach ($value in $Region) { $cli += "$value" }
    }
    if ($FlipY) { $cli += '--flip-y' }
    if ($Reverse) { $cli += '--reverse' }
    if ($Once) { $cli += '--once' }
    if ($CaptureOnly) { $cli += '--capture-only' }
    if ($ForceOnce) { $cli += '--force-once' }
    if ($Simulate) { $cli += '--simulate' }
    if ($DiagnoseStart) { $cli += '--diagnose-start' }
    if ($ObserveDown) { $cli += "--observe-down" }
    if ($DiagnoseOne) { $cli += "--diagnose-one" }
    if ($CompareMovement) { $cli += "--compare-movement" }
    if ($CaptureMovementFrames) { $cli += "--capture-movement-frames" }
    if ($CapturePassiveFrames) { $cli += "--capture-passive-frames" }
    if ($CapturePassiveJackets) { $cli += "--capture-passive-jackets" }
    if ($Screen) { $cli += '--screen' }
    if ($PrepareOnly) { $cli += '--prepare-only' }
    Write-Host '[WAIT] Windows uv: preparing fixed dependencies in an isolated environment (.venv unchanged)'
    & $uv run --isolated --locked --python 3.12 python -u -m tools.select_collection @cli
    if ($LASTEXITCODE -ne 0) { throw "Collection stopped (exit $LASTEXITCODE). Keep committed captures and inspect the reason." }
}
finally {
    Pop-Location
}
