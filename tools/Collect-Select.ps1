[CmdletBinding()]
param(
    [ValidateSet('Manual','Down','All','ReviewNew')][string]$Mode = 'Manual',
    [ValidateRange(1,10000)][int]$Count = 2,
    [ValidateRange(1,999)][int]$Session = 1,
    [string]$Calibration,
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
    [string]$InputFile,
    [switch]$Screen,
    [string]$ReviewDir,
    [string]$Addon,
    [string]$Condition,
    [switch]$PrepareOnly
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Push-Location $repo
try {
    Write-Host "[START] Mode=$Mode Count=$Count Session=$Session Sender=$Sender"
    if (!(Test-Path -LiteralPath '.env' -PathType Leaf)) { throw 'Create .env with WUV pointing to Windows uv.exe' }
    $lines = @(Get-Content -Encoding UTF8 -LiteralPath '.env' | Where-Object { $_ -match '^WUV=' })
    if ($lines.Count -ne 1) { throw 'Set exactly one WUV= line in .env (Windows uv path)' }
    $uv = ($lines[0] -split '=', 2)[1].Trim().Trim('"').Trim("'")
    if ($env:OS -eq 'Windows_NT' -and $uv -match '^/mnt/([A-Za-z])/(.+)$') {
        $uv = '{0}:\{1}' -f $Matches[1].ToUpperInvariant(), $Matches[2].Replace('/','\')
    }
    if (-not $uv -or !(Get-Command -Name ([System.Management.Automation.WildcardPattern]::Escape($uv)) -CommandType Application -ErrorAction SilentlyContinue)) {
        throw "Cannot find Windows uv '$uv'. Set WUV in .env to an existing uv.exe (C:\Users\NAME\.local\bin\uv.exe or /mnt/c/Users/NAME/.local/bin/uv.exe)."
    }
    if (-not $Simulate -and -not $Calibration) { throw '-Calibration is required except with -Simulate' }
    $cli = @('--mode',$Mode,'--count',"$Count",'--session',"$Session",
             '--sender',$Sender,'--rotate',$Rotate)
    if ($Calibration) { $cli += @('--calibration',$Calibration) }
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
    if ($Screen) { $cli += '--screen' }
    if ($PrepareOnly) { $cli += '--prepare-only' }
    Write-Host '[WAIT] Windows uv: preparing fixed dependencies in an isolated environment (.venv unchanged)'
    # Windows PowerShell wraps redirected native stderr (including uv progress)
    # as ErrorRecord. Convert only this command's streams to log lines.
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $global:LASTEXITCODE = $null
        & $uv run --isolated --locked --python 3.12 python -u -m tools.select_collection @cli 2>&1 |
            ForEach-Object { $_.ToString() }
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($null -eq $code) { throw "Failed to start Windows uv '$uv'. Check WUV in .env." }
    if ($code -ne 0) { throw "Collection stopped (exit $code). Keep committed captures and inspect the reason." }
}
finally {
    Pop-Location
}
