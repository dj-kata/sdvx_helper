#requires -Version 5.1
param([switch]$Fast)
$ErrorActionPreference = 'Stop'
$expected = (Read-Host 'PR B HEAD (40桁)').Trim()
if ($expected -notmatch '^[a-fA-F0-9]{40}$') { throw 'HEAD required' }
$line = @(Get-Content -LiteralPath '.env' -Encoding UTF8 | Where-Object { $_ -match '^WUV=' })
if ($line.Count -ne 1) { throw 'Check WUV' }
$uv = $line[0].Substring(4).Trim().Trim('"').Trim("'")
if ($uv -match '^/mnt/([a-zA-Z])/(.+)$') { $uv = $Matches[1] + ':\' + $Matches[2].Replace('/','\') }
if ($uv -notmatch '^[A-Za-z]:\\.*uv\.exe$' -or !(Test-Path -LiteralPath $uv -PathType Leaf)) { throw 'Windows uv.exe required' }
function Read-ExistingPath($prompt) {
  $item = Get-Item -LiteralPath ((Read-Host $prompt).Trim().Trim('"')) -Force
  if ($item.FullName -notmatch '^[A-Za-z]:') { throw 'Use a local Windows path' }
  $path = $item.FullName
  while ($item) {
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked input/output path' }
    if ($item.PSIsContainer) { $item = $item.Parent } else { $item = $item.Directory }
  }
  $path
}
$root = Read-ExistingPath '撮影ルート'
$cal = Read-ExistingPath '右欄校正JSON'
$sheet = Read-ExistingPath '61曲候補表JSON'
$parent = Read-ExistingPath '作業親フォルダ'
if (!(Test-Path -LiteralPath $root -PathType Container) -or !(Test-Path -LiteralPath $parent -PathType Container)) { throw 'Directory required' }
$base = Join-Path $parent ('PR B 比較 ' + [guid]::NewGuid().ToString('N'))
$old = Join-Path $base '旧版'
$pre = Join-Path $base 'R6前'
$new = Join-Path $base '新版'
$run = Join-Path $base '比較結果'
git fetch --no-tags https://github.com/dj-kata/sdvx_helper.git refs/heads/codex/select-review-b
if ($LASTEXITCODE) { throw 'fetch failed' }
$head = git rev-parse FETCH_HEAD
if ($LASTEXITCODE -or $head -ne $expected) { throw 'review HEAD mismatch' }
git merge-base --is-ancestor 808c8ca2f8c12f25d7afbf520943b745c0ba7be2 $head
if ($LASTEXITCODE) { throw 'main not integrated' }
foreach ($protected in @($root, (Get-Location).Path, (Split-Path -LiteralPath $cal), (Split-Path -LiteralPath $sheet))) {
  $prefix = $protected.TrimEnd('\') + '\'
  if ($base.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)) { throw 'Choose a separate work parent' }
}
New-Item -ItemType Directory -Path $base | Out-Null
git worktree add --detach "$old" 9a7836fc1254d191f93b0b64edf49b751fbdc42e
if ($LASTEXITCODE) { throw 'baseline checkout failed' }
git worktree add --detach "$pre" f65d2923e5922e5ac35269d15d01e117bd75ac5b
if ($LASTEXITCODE) { throw 'pre-R6 checkout failed' }
git worktree add --detach "$new" $head
if ($LASTEXITCODE) { throw 'current checkout failed' }
$v2 = '75ac319af635217ba3509738169b67b432d8561b168076a732624408888f6c78'
$v3 = 'fe1dd343892f43cf2c89e998251a88bba96528a0eb7326f0ace63f611a3dc072'
function Assert-Master($path,$hash) {
  if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $hash) { throw "master mismatch: $path" }
}
Assert-Master (Join-Path $old 'resources/musiclistv2.sdvxh') $v2
Assert-Master (Join-Path $new 'resources/musiclistv2.sdvxh') $v2
Assert-Master (Join-Path $new 'resources/musiclistv3.sdvxh') $v3
if ((Get-Content -LiteralPath $sheet -Encoding UTF8 -Raw | ConvertFrom-Json).origin_master_sha256 -ne $v2) { throw 'candidate origin mismatch' }
Push-Location -LiteralPath $new
try {
  $options = @()
  if ($Fast) { $options += '--fast' }
  & $uv run --isolated --locked --no-env-file --python 3.12 python -B -m tools.select_compare "$root" "$cal" "$old" "$run" --sheet "$sheet" --require-v3 --pre-r6 "$pre" @options
  if ($LASTEXITCODE) { throw 'comparison failed' }
  Write-Host "比較結果: $run"
} finally { Pop-Location }
