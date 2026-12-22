# Local only. Call after the diagnostic writers have closed.
param(
    [Parameter(Mandatory)][string]$RunDir,
    [switch]$NormalExh
)
$ErrorActionPreference = 'Stop'
$Paths = @('diagnostics', 'api-events.jsonl', 'r12-summary.json', 'revision.txt') |
    ForEach-Object { Join-Path $RunDir $_ } |
    Where-Object { Test-Path -LiteralPath $_ }
$Name = if ($NormalExh) { 'spout-normal-exh-diagnostics.zip' } else { 'capture-diagnostics.zip' }
$Bundle = Join-Path $RunDir $Name
Compress-Archive -LiteralPath $Paths -DestinationPath $Bundle
Write-Host "Private diagnostics (nothing uploaded): $Bundle"
