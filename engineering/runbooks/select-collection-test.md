# PR #75 自動収集のWindows実機試験

PowerShell 7。既存の作業ツリーや .venv、通常版バイナリ、既存収集先には書き込まない。
ソースの .env に Windows 版 uv の WUV が1行必要。校正 JSON と参照 PNG は既存セットを読み取り専用で使う。
試験は OBS Spout とゲームを監視できる状態で、一段ずつ行う。

## 1～3　最新HEAD、校正、Simulate

ソースのルートで実行。PR の最終検証コメントにある SHA と tree を入力する。
隔離 worktree と試験データは確認のため残す。

```powershell
$ErrorActionPreference = 'Stop'
$src = (Get-Location).Path
$expected = (Read-Host 'PR #75 の検証済み HEAD (40桁)').Trim()
$tree = (Read-Host '検証済み tree (40桁)').Trim()
git fetch origin refs/heads/codex/select-jacket-collection
if ($LASTEXITCODE -ne 0) { throw 'fetch failed' }
$head = git rev-parse FETCH_HEAD
if ($head -ne $expected -or (git rev-parse 'FETCH_HEAD^{tree}') -ne $tree) { throw 'HEAD/tree mismatch' }
$base = Join-Path $env:LOCALAPPDATA ("sdvx-test-" + [guid]::NewGuid())
$work = Join-Path $base 'source'
git worktree add --detach $work $head
if ($LASTEXITCODE -ne 0) { throw 'worktree failed' }
$line = @(Get-Content -LiteralPath (Join-Path $src '.env') | Where-Object { $_ -match '^WUV=' })
if ($line.Count -ne 1) { throw 'Check WUV' }
$wuv = ($line[0] -split '=',2)[1].Trim().Trim('"').Trim("'")
if (!(Test-Path -LiteralPath $wuv -PathType Leaf)) { throw 'Check Windows uv' }
Set-Location $work
Set-Content -LiteralPath .env -Value $line[0] -Encoding utf8NoBOM -NoNewline
$cal = (Resolve-Path -LiteralPath ((Read-Host '校正JSONの絶対パス').Trim().Trim('"'))).Path
& $wuv run --isolated --locked --python 3.12 python -B -c 'import sys,SpoutGL,imagehash; from pathlib import Path; from tools.select_collection_capture import load_calibration; c=load_calibration(Path(sys.argv[1])); assert set(c["digits"])==set(range(10)); print(c["identity"]["json_sha256"],len(c["identity"]["templates"]))' $cal
if ($LASTEXITCODE -ne 0) { throw 'dependency/calibration check failed' }
.\tools\Collect-Select.ps1 -Mode All -Count 3 -Simulate
```

校正のハッシュと参照枚数を手元の記録と照合する。模擬試験の期待値は2曲7件、→→→↓←←↓、folder_boundary。実キーは送らない。

## 4～12　実機

次の関数を一度定義する。必要なら sender、回転、反転、領域を従来の設定に合わせる。
各試行で新規出力を使い、ログはその外側に置く。Ctrl+C や F9 で停止後は結果を調べてから再開する。

```powershell
function Invoke-SelectionTrial([string]$Mode, [int]$Count) {
    $script:trial = Join-Path $base ("$Mode-$Count-" + [guid]::NewGuid())
    $options = @{ Mode=$Mode; Count=$Count; Calibration=$cal; Out=$trial; Sender='Spout_OBS_Filter'; Rotate='auto' }
    if ($Mode -eq 'Manual') { $options.Once = $true }
    Write-Host $trial
    & .\tools\Collect-Select.ps1 @options *>&1 | Tee-Object -FilePath "$trial.log"
}
```

初めに楽曲を選択。Manual は撮影のみ。Down / All は READY を確認してからゲームを前面にし、F8 を押して離す。
開始後は自分で選曲操作をしない。意図しない動作は F9 で中止。以下は**一行ずつ**実行し、結果を確認してから次へ進む。

```powershell
Invoke-SelectionTrial Manual 1  # 4　5画像が同じ選択に対応
Invoke-SelectionTrial Down 2    # 5　↓1回
Invoke-SelectionTrial Down 10   # 6　↓9回
Invoke-SelectionTrial All 1     # 7　ADVまたはEXHから。3～4枠を各1回
Invoke-SelectionTrial All 3     # 8　端から次曲へ。余分な↓なし
Invoke-SelectionTrial All 3     # 9　3枠と4枠の混在。架空の第4枠なし
Invoke-SelectionTrial Down 2    # 10　BEST表示あり・なしを含む位置
Invoke-SelectionTrial Down 2    # 11　パック末尾またはALL最終曲から。1保存で正常終了
Invoke-SelectionTrial All 100   # 12　短時間試験に問題がない場合の連続試験
```

第4枠→3枠曲のEXH→第4枠の引き継ぎは該当箇所から Down 3 でも確認する。

Count は開始曲を含む1～10,000曲（既定2）。全曲フォルダの先頭から末尾まで試す場合は、短時間試験後に次を実行する。1,895曲の場合もフォルダで停止し、周回しない。

```powershell
Invoke-SelectionTrial All 10000
```

## 各試行の確認

```powershell
$progress = Get-Content -Raw -LiteralPath (Join-Path $trial 'collection-progress.json') | ConvertFrom-Json
$progress.stop_reason
$progress.metrics
$progress.possible_double_moves | Format-Table
Select-String -LiteralPath "$trial.log" -Pattern 'CHANGE|CAPTURE|DUPLICATE|MOVE|STOP|SUMMARY'
Get-ChildItem -LiteralPath $trial -Directory -Filter 'chart_*' | Sort-Object Name | ForEach-Object {
    $meta = Get-Content -Raw -LiteralPath (Join-Path $_.FullName 'meta.json') | ConvertFrom-Json
    [pscustomobject]@{ Capture=$_.Name; Slot=$meta.observed_slot; Levels=($meta.observed_levels -join '/'); Ms=$meta.source.elapsed_ms; PNG=@(Get-ChildItem -LiteralPath $_.FullName -Filter '*.png').Count }
} | Format-Table
Invoke-Item -LiteralPath $trial
```

- 原寸の jacket.png でぼけ、切替途中、BEST 帯の保持を確認。title、title_right、difficulty、levels と選択が一致するか照合する。
- 画面で数えた枠数と charts = saved + duplicates を比較。crossings は通過のみ。重複ならログの既存保存先も確認。各保存先の PNG は5枚。
- CHANGE は入力から変化フレームまで、CAPTURE の frame_ms は取得まで、save_ms は照合・保存・進捗更新の合計。実機では elapsed_ms と mean_ms も記録する。Simulate の仮想時間とは区別する。
- possible_double_moves の song、previous、capture と目視の移動量を比較。不足分は手動で再選択。unknown は判定不能。フォルダ自体の保存や追加キーがないことを確認する。
- 時間切れや失焦は stop_reason と最後の確定先を控える。既存原本や校正を変更せず、画像・ログは非公開で保管する。

### M7 保存後の確認（N2）

保存後の次のキー入力前に `selection changed before input` で停止しないか記録する。停止したらジャケットの高精細化、数字やメダルの表示変化の有無を確認する。↓の保存候補を判断するR1とは別の確認で、判定条件は変更していない。

待機時間の影響を調べる場合は隔離した作業ツリーの tools/select_collection.py で QUALITY_MS だけを200または300に変更し、同じ位置から別の試行として実行する。既定250の結果と画質・停止理由・frame_msを比較し、記録に設定値を添える。試験後は250に戻す。
