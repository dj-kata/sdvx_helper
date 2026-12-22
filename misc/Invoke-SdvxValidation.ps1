# Build and validate a clean, committed SDVX Helper snapshot.
[CmdletBinding()]
param(
    [switch]$BuildOnly,
    [switch]$DiagnoseNormalExh,
    [switch]$DiagnoseCapture,
    [ValidateSet('NOV', 'ADV', 'EXH', 'MXM')][string]$DiagnosticDifficulty,
    [string]$Uv,
    [string]$OutputRoot = (Join-Path $env:LOCALAPPDATA 'SDVX-Helper-Validation'),
    [ValidateRange(1, 65535)][int]$Port = 18770,
    [ValidateRange(1, 100)][int]$ExpectedPlays = 2,
    [ValidateSet('spout', 'direct_window', 'obs_websocket')][string]$CaptureMethod = 'spout',
    [ValidateNotNullOrEmpty()][string]$SpoutSender = 'Spout_OBS_Filter'
)

$ErrorActionPreference = 'Stop'
if ($DiagnoseNormalExh -and ($BuildOnly -or $CaptureMethod -ne 'spout')) {
    throw '-DiagnoseNormalExh requires an interactive Spout run.'
}
if ($DiagnoseCapture -and ($BuildOnly -or $DiagnoseNormalExh)) {
    throw '-DiagnoseCapture requires its own interactive run.'
}
$CollectDiagnostics = $DiagnoseNormalExh -or $DiagnoseCapture
if ($DiagnoseNormalExh -or ($DiagnoseCapture -and -not $PSBoundParameters.ContainsKey('ExpectedPlays'))) {
    $ExpectedPlays = 1
}
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw 'Use Windows PowerShell and Windows uv.' }
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not $Uv) {
    $Uv = 'uv'
    $DotEnv = Join-Path $Root '.env'
    if (Test-Path -LiteralPath $DotEnv -PathType Leaf) {
        $Line = Get-Content -LiteralPath $DotEnv | Where-Object { $_ -match '^\s*WUV\s*=' } | Select-Object -First 1
        if ($Line) { $Uv = ($Line -split '=', 2)[1].Trim().Trim('"').Trim("'") }
    }
}
Push-Location $Root
try { $Uv = (Get-Command -CommandType Application $Uv -ErrorAction Stop).Source }
finally { Pop-Location }

$OutputRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputRoot)
$RootPrefix = $Root.TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar
if ($OutputRoot.TrimEnd('\', '/') -ieq $Root.TrimEnd('\', '/') -or
    $OutputRoot.StartsWith($RootPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Use an output directory outside the checkout.'
}
[void](New-Item -ItemType Directory -Path $OutputRoot -Force)
$RunName = "$(Get-Date -Format yyyyMMdd-HHmmss)-$([Guid]::NewGuid().ToString('N').Substring(0, 8))"
$RunDir = (New-Item -ItemType Directory -Path (Join-Path $OutputRoot $RunName)).FullName
$Archive = Join-Path $RunDir 'source.zip'
$Source = Join-Path $RunDir 'source'

function Assert-Exit([string]$Step) {
    if ($LASTEXITCODE -ne 0) { throw "$Step failed (exit $LASTEXITCODE)." }
}

Push-Location $Root
try {
    $Revision = git rev-parse --verify HEAD
    Assert-Exit 'Read source revision'
    git archive --format=zip "--output=$Archive" $Revision
    Assert-Exit 'Stage committed source'
}
finally { Pop-Location }

Expand-Archive -LiteralPath $Archive -DestinationPath $Source
Remove-Item -LiteralPath $Archive
[IO.File]::WriteAllText((Join-Path $RunDir 'revision.txt'), "$Revision`n")
$Profile = Join-Path $Source 'misc\calibration\s2b-r26.json'
$ExpectedProfile = '9936ec5f19980678a23a88e955e67536316a9f53080b6c992faf60e0116b2eb0'
if ((Get-FileHash -LiteralPath $Profile -Algorithm SHA256).Hash -ne $ExpectedProfile) {
    throw 'Unexpected OCR calibration profile.'
}

# Do not pass runtime credentials from a developer shell to validation
# subprocesses, even when the committed snapshot supports Portal/notifications.
$RuntimeKeys = @('maya2_key', 'GOOGLE_APPLICATION_CREDENTIALS',
    'SDVX_HELPER_UNKNOWN_JACKET_RESULT_NOV_WEBHOOK_URL',
    'SDVX_HELPER_UNKNOWN_JACKET_RESULT_ADV_WEBHOOK_URL',
    'SDVX_HELPER_UNKNOWN_JACKET_RESULT_EXH_WEBHOOK_URL',
    'SDVX_HELPER_UNKNOWN_JACKET_RESULT_APPEND_WEBHOOK_URL',
    'SDVX_HELPER_MISSING_JACKET_HASH_EDIT_WEBHOOK_URL')
$SavedEnv = @{}
Push-Location $Source
try {
    foreach ($Key in $RuntimeKeys) {
        $SavedEnv[$Key] = [Environment]::GetEnvironmentVariable($Key, 'Process')
        [Environment]::SetEnvironmentVariable($Key, $null, 'Process')
    }
    Write-Host "Building $Revision in $RunDir"
    & $Uv run --isolated --locked --no-env-file --python 3.12 python setup.py build
    Assert-Exit 'Build'
    $App = Join-Path $Source 'sdvx_helper'
    $Exe = Join-Path $App 'sdvx_helper.exe'
    if (-not (Test-Path -LiteralPath $Exe -PathType Leaf)) { throw 'Expected executable was not built.' }
    foreach ($Name in @('portal_secret.txt', 'jacket_webhooks.env', '.env', 'config.json')) {
        if (Test-Path -LiteralPath (Join-Path $App $Name)) {
            throw "Unexpected settings/credential file: $Name. Do not share this build."
        }
    }
    $AppProfile = Join-Path $App 'validation-profile.json'
    Copy-Item -LiteralPath $Profile -Destination $AppProfile
    [IO.File]::WriteAllText((Join-Path $App 'validation-revision.txt'), "$Revision`n")
    Write-Host "Application: $App"
    if ($BuildOnly) {
        if ($env:GITHUB_OUTPUT) {
            [IO.File]::AppendAllText($env:GITHUB_OUTPUT, "app_path=$App`n", [Text.UTF8Encoding]::new($false))
        }
        return
    }

    # Reject an occupied port before starting or recording. The API
    # has no authentication; do not deliberately attach to another app.
    $Probe = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $Port)
    $Probe.ExclusiveAddressUse = $true
    try { $Probe.Start() }
    catch { throw "Validation port $Port is already in use or unavailable. Pick another -Port." }
    finally { $Probe.Stop() }

    # Never override existing settings. The only file written is in a
    # fresh app working directory, with no copied user config/DB/credentials.
    $ConfigPath = Join-Path $App 'config.json'
    if (Test-Path -LiteralPath $ConfigPath) { throw 'Unexpected existing test config.' }
    $Config = [ordered]@{
        developer_api_enabled = $true
        developer_api_port = $Port
        capture_method = $CaptureMethod
        spout_sender_name = $SpoutSender
        mobile_score_server_enabled = $false
        obs_control_enabled = $false
    }
    [IO.File]::WriteAllText($ConfigPath, ($Config | ConvertTo-Json -Depth 3),
                            ([Text.UTF8Encoding]::new($false)))

    $SavedProfile = $env:SDVX_PLAY_SCORE_CALIBRATION
    $SavedDiagnostics = $env:SDVX_PLAY_SCORE_DIAGNOSTICS
    $SavedCaptureDiagnostics = $env:SDVX_CAPTURE_DIAGNOSTICS
    $DiagnosticDir = $null
    if ($CollectDiagnostics) {
        $DiagnosticDir = (New-Item -ItemType Directory -Path (Join-Path $RunDir 'diagnostics')).FullName
    }
    try {
        $env:SDVX_PLAY_SCORE_CALIBRATION = $AppProfile
        $env:SDVX_PLAY_SCORE_DIAGNOSTICS = $DiagnosticDir
        $env:SDVX_CAPTURE_DIAGNOSTICS = $DiagnosticDir
        $Helper = Start-Process -FilePath $Exe -WorkingDirectory $App -PassThru
    }
    finally {
        $env:SDVX_PLAY_SCORE_CALIBRATION = $SavedProfile
        $env:SDVX_PLAY_SCORE_DIAGNOSTICS = $SavedDiagnostics
        $env:SDVX_CAPTURE_DIAGNOSTICS = $SavedCaptureDiagnostics
    }

    $Events = Join-Path $RunDir 'api-events.jsonl'
    $Summary = Join-Path $RunDir 'r12-summary.json'
    Write-Host "Private log: $Events"
    Write-Host 'Close other Helper instances using this port before testing.'
    $ExtraRecordArgs = @()
    if ($DiagnoseNormalExh) {
        $ExtraRecordArgs = @('--expected-difficulty', 'EXH', '--stop-after-confirmed')
        Write-Host 'After Connected, select one EXH chart in normal score display. Leave the result visible until confirmation.'
        Write-Host 'If no confirmation arrives, Ctrl+C saves the incomplete diagnostics.'
    } elseif ($DiagnoseCapture) {
        $ExtraRecordArgs = @('--stop-after-confirmed')
        if ($DiagnosticDifficulty) { $ExtraRecordArgs += @('--expected-difficulty', $DiagnosticDifficulty) }
        Write-Host 'Configure the capture source in the validation Helper, then start at song selection.'
        Write-Host "Play $ExpectedPlays chart(s) in the desired score display. Keep each result visible until confirmation."
        Write-Host 'If no confirmation arrives, Ctrl+C saves the incomplete diagnostics.'
    }
    try {
        & $Uv run --isolated --locked --no-env-file --python 3.12 python -X utf8 -B -m misc.verify_r12_live `
            --port $Port --expected-plays $ExpectedPlays --log $Events --summary $Summary @ExtraRecordArgs
        $RecorderExit = $LASTEXITCODE
    }
    finally {
        if ($CollectDiagnostics) {
            # Close only the staged app we launched so its writers can flush.
            # Never terminate it or zip a running collector.
            $Helper.Refresh()
            if (-not $Helper.HasExited -and $Helper.CloseMainWindow()) {
                [void]$Helper.WaitForExit(20000)
            }
            if ($Helper.HasExited) {
                $Paths = @($DiagnosticDir, $Events, $Summary, (Join-Path $RunDir 'revision.txt')) |
                    Where-Object { Test-Path -LiteralPath $_ }
                if (Get-ChildItem -LiteralPath $DiagnosticDir | Select-Object -First 1) {
                    $BundleName = if ($DiagnoseNormalExh) { 'spout-normal-exh-diagnostics.zip' } else { 'capture-diagnostics.zip' }
                    $Bundle = Join-Path $RunDir $BundleName
                    Compress-Archive -LiteralPath $Paths -DestinationPath $Bundle
                    Write-Host "Private diagnostics (nothing uploaded): $Bundle"
                } else {
                    Write-Warning "No application diagnostic samples were written. Check the selected capture input. Logs: $RunDir"
                }
            } else {
                Write-Warning "Close the validation Helper to flush diagnostics. Private files: $RunDir"
            }
        }
    }
    if ($RecorderExit -eq 2 -and $CollectDiagnostics) {
        Write-Warning 'Chart handoff or play identity was not verified. See the separate checks in the saved summary.'
    } elseif ($RecorderExit -ne 0) {
        throw "R12 validation failed (exit $RecorderExit)."
    }
}
finally {
    foreach ($Key in $SavedEnv.Keys) {
        [Environment]::SetEnvironmentVariable($Key, $SavedEnv[$Key], 'Process')
    }
    Pop-Location
}
