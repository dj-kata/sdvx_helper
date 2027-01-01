# PR #75 自動収集のWindows実機試験

Windows PowerShell 5.1 / PowerShell 7。既存の作業ツリーや .venv、通常版バイナリ、既存収集先には書き込まない。
ソースの .env に Windows 版 uv の WUV が1行必要。Windows パスと /mnt/c/... 形式を利用できる。校正 JSON と参照 PNG は既存セットを読み取り専用で使う。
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
$line = @(Get-Content -Encoding UTF8 -LiteralPath (Join-Path $src '.env') | Where-Object { $_ -match '^WUV=' })
if ($line.Count -ne 1) { throw 'Check WUV' }
[System.IO.File]::WriteAllText((Join-Path $work '.env'), $line[0], [System.Text.UTF8Encoding]::new($false))
Set-Location -LiteralPath $work
$cal = (Resolve-Path -LiteralPath ((Read-Host '校正JSONの絶対パス').Trim().Trim('"'))).Path
.\tools\Collect-Select.ps1 -Mode All -Count 3 -Simulate
```

実機開始前に校正JSONの Get-FileHash と参照枚数を手元の記録と照合する。Simulate は模擬校正を使う。模擬試験の期待値は2曲7件、→→→↓←←↓、folder_boundary、品質集計3項目は0。実キーは送らない。

## 4以降　実機

同じ端末で次の関数を定義する。uv の標準エラーはラッパー内でログ用に変換するため、呼び出し側で全ストリームをまとめない。必要なら sender、回転、反転、領域を従来の設定に合わせる。
各試行で新規出力を使い、ログはその外側に置く。Ctrl+C や F9 で停止後は結果を調べてから再開する。

```powershell
function Invoke-SelectionTrial([string]$Mode, [int]$Count) {
    $script:trial = Join-Path $base ("$Mode-$Count-" + [guid]::NewGuid())
    $options = @{ Mode=$Mode; Count=$Count; Calibration=$cal; Out=$trial; Sender='Spout_OBS_Filter'; Rotate='auto' }
    if ($Mode -eq 'Manual') { $options.Once = $true }
    Write-Host $trial
    & .\tools\Collect-Select.ps1 @options | Tee-Object -FilePath "$trial.log"
}
```

初めに楽曲を選択。Manual は撮影のみ。Down / All は READY を確認してからゲームを前面にし、F8 を0.5秒程度押して離す。押しっぱなしで起動しても開始しないこと、確認途中で離して READY に戻ったら次の新規押下まで保存・送信しないことも確認する。
開始後は自分で選曲操作をしない。意図しない動作は F9 で中止。以下は**一行ずつ**実行し、結果を確認してから次へ進む。

```powershell
Invoke-SelectionTrial Manual 1  # 5画像と選択が一致
Invoke-SelectionTrial Down 2    # F8で開始し、↓1回
Invoke-SelectionTrial All 1     # ごりらがいるんだ NOV開始
Invoke-SelectionTrial All 1     # 同 EXH開始
Invoke-SelectionTrial All 1     # Enchanté BEST枠あり
Invoke-SelectionTrial All 5     # Earthquake Super Shock NOV開始、Erlungを通過
Invoke-SelectionTrial All 1     # Adrenaline Rush 第4譜面開始
Invoke-SelectionTrial All 3     # レベル別フォルダでも次曲の実際の枠を確認
Invoke-SelectionTrial All 10    # ALL末尾3曲から。3曲で folder_boundary
Invoke-SelectionTrial All 100   # 短時間試験後、ALL先頭から
```

第4枠→3枠曲のEXH→第4枠の引き継ぎは該当箇所から Down 3 でも確認する。

Count は開始曲を含む1～10,000曲（既定2）。全曲フォルダの先頭から末尾まで試す場合は、短時間試験後に次を実行する。1,895曲の場合もフォルダで停止し、周回しない。

```powershell
Invoke-SelectionTrial All 10000
```

## 各試行の確認

```powershell
function Show-SelectionTrial {
$progress = Get-Content -Encoding UTF8 -Raw -LiteralPath (Join-Path $trial 'collection-progress.json') | ConvertFrom-Json
$progress.stop_reason
$progress.metrics
$progress.possible_double_moves | Format-Table
$progress.low_quality_captures | Format-Table song,slot,difficulty,level,frame_ms,sx,sy,quality_skipped,path -AutoSize -Wrap
Select-String -LiteralPath "$trial.log" -Pattern 'LOW_QUALITY|WARN|DIAG|CHANGE|CAPTURE|DUPLICATE|MOVE|STOP|SUMMARY'
Get-ChildItem -LiteralPath $trial -Directory -Filter 'chart_*' | Sort-Object Name | ForEach-Object {
    $meta = Get-Content -Encoding UTF8 -Raw -LiteralPath (Join-Path $_.FullName 'meta.json') | ConvertFrom-Json
    [pscustomobject]@{ Capture=$_.Name; Slot=$meta.observed_slot; Levels=($meta.observed_levels -join '/'); Ms=$meta.source.elapsed_ms; PNG=@(Get-ChildItem -LiteralPath $_.FullName -Filter '*.png').Count }
} | Format-Table
}
Show-SelectionTrial
```

- 原寸の jacket.png でぼけ、切替途中、BEST 帯の保持を確認。title、title_right、difficulty、levels と選択が一致するか照合する。
- 画面で数えた枠数と charts = saved + duplicates を比較。crossings は通過のみ。重複ならログの既存保存先も確認。各保存先の PNG は5枚。
- CHANGE は入力から変化フレームまで、CAPTURE の frame_ms は取得まで、save_ms は照合・保存・進捗更新の合計。実機では elapsed_ms と mean_ms も記録する。Simulate の仮想時間とは区別する。
- possible_double_moves の song、previous、capture と目視の移動量を比較。不足分は手動で再選択。unknown は判定不能。フォルダ自体の保存や追加キーがないことを確認する。
- 時間切れや失焦は stop_reason と最後の確定先を控える。既存原本や校正を変更せず、画像・ログは非公開で保管する。

### M7 保存後の確認（N2）

保存後の次のキー入力前に `selection changed before input` で停止しないか記録する。停止したらジャケットの高精細化、数字やメダルの表示変化の有無を確認する。↓の保存候補を判断するR1とは別の確認で、判定条件は変更していない。

停止時は DIAG の before / after（1始まり、認識不能は UNKNOWN）、field（先に変化した項目、該当なしは none）、jacket_distance を保存する。自動再開はしない。

## 画質と所要時間

Down / All は初回の F8 解放、以後は矢印押下から400 ms以降の有効な新規取得で判定する。sx と sy がともに0.15以上なら待ち直し、通常画質になった時点で保存する。900 ms以降の最初の有効候補も低画質なら警告付きで新規保存し、次へ進む。既存撮影との重複は新規保存に含めない。1000 msの期限を延長せず、古い画像は使わない。

各試行後に Show-SelectionTrial で metrics の quality_retries（待ち直した譜面数）、quality_skipped_frames（見送り枚数）、low_quality_accepted（今回の低画質新規保存数）をログと照合する。ALL 100 は依頼者の旧400～800 ms実測（370保存、低画質3件、278.782秒）と比較し、条件の違いも記録する。

## 低画質保存一覧と手動再収集

新規保存時に WARN、終了時に今回分だけ LOW_QUALITY が出る。0件なら SUMMARY の low_quality_accepted が0で、一覧表示はない。F9やエラー停止時も確定済みの分を確認する。収集先直下の collection-progress.json の low_quality_captures は再開前も含む保存順の履歴。旧版の記録は遡って追加しない。対応済みの行も残るので path で区別し、再撮影先を別途控える。

- song は各実行の開始曲を1とした曲順、slot は左から1～4、difficulty は nov / adv / exh / APPEND。level は選択枠の実測値、observed_levels は左からの全枠（空欄は null）。
- path は収集先からの相対フォルダ名。frame_ms は起点から取得までの時間、sx / sy は横 / 縦の判定値、quality_skipped はその譜面で見送った枚数。

Windows PowerShell 5.1 で確認する。端末を開き直した場合は $trial に元の収集先の絶対パスを設定する。

```powershell
$p = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $trial 'collection-progress.json') | ConvertFrom-Json
$p.low_quality_captures | Format-List *
```

1. 対象の path 内の title.png、title_right.png、difficulty.png、levels.png と jacket.png で曲・譜面・画質を目視確認する。元の収集を停止し、ゲームでその曲と枠を選び、高画質表示を確認する。
2. 上の準備を済ませた端末で、次のコマンドを対象ごとに実行する。Manual は F8 不要。安定した選択を1件撮影する。自動画質判定は行わないため、新しい5画像を必ず目視確認する。

```powershell
$retry = Join-Path $base ("retake-" + [guid]::NewGuid())
.\tools\Collect-Select.ps1 -Mode Manual -Once -Calibration $cal -Out $retry
Get-ChildItem -LiteralPath $retry -Directory -Filter 'chart_*'
```

3. 同一収集先では完全一致・再撮影一致の重複判定がある。上の例は毎回別の空の収集先を使い、原本を変更しない。同じ収集先で重複でも別撮影として残す場合のみ Manual の -ForceOnce を使う。
4. 元の ReviewNew では低画質の撮影を「再撮影」または却下にして承認対象から外す。再撮影先は次のコマンドで別途レビューする。既存の addon や条件を使う場合は元と同じ -Addon、-Condition を指定する。

```powershell
.\tools\Collect-Select.ps1 -Mode ReviewNew -Calibration $cal -Out $retry
```

曲キーと譜面を確認し、高画質の代表だけを承認する。[レビューと書き出し](../../tools/select_review.md)の後、[登録手順](../../tools/select_register.md)に従う。再撮影だけでは既存の承認・登録は変わらない。旧画像をすでに登録した場合は自動置換されないため、登録済みの内容を確認する。
