# PR B の比較と Windows 実機確認

PR A (#98) を含む main `808c8ca2f8c12f25d7afbf520943b745c0ba7be2` を取り込み済み。
提案・GUI再検証・登録は同じチェックアウトの `tools/select_capture.py` の MASTER（`resources/musiclistv3.sdvxh`）を使います。
旧処理は9a7836fのまま固定します。実比較は **必ず --require-v3 付き**。旧版の提案・承認台帳・addon は保管し、指紋の付け替えや上書きはしません。候補表の origin_master_sha256 は調査元のv2のまま、現v3で再照合します。全段階でaddonは指定しません。

## Windows PowerShell 5.1：まず比較だけ

GitとWindows版uv.exeを使用。元のリポジトリ直下で実行し、PR報告にあるレビュー対象の **HEAD（40桁）** を入力します。元の作業ツリーは切り替えません。旧版と新版を別の新規worktreeに置きます。入力は差替済みの撮影ルート（chart_*の親）、更新済み右欄校正JSON、61曲候補表、既存の作業親フォルダの順です。作業親はリポジトリ・撮影・校正の外に置きます。比較中は入力を変更しないでください。出力先を再利用せず、失敗した場合も新規実行します。

```powershell
& {
  $ErrorActionPreference = 'Stop'
  $expected = (Read-Host 'PR B HEAD (40桁)').Trim()
  if ($expected -notmatch '^[a-fA-F0-9]{40}$') { throw 'HEAD required' }
  $line = @(Get-Content -LiteralPath '.env' -Encoding UTF8 | Where-Object { $_ -match '^WUV=' })
  if ($line.Count -ne 1) { throw 'Check WUV' }
  $uv = $line[0].Substring(4).Trim().Trim('"').Trim("'")
  if ($uv -match '^/mnt/([a-zA-Z])/(.+)$') { $uv = $Matches[1] + ':\' + $Matches[2].Replace('/','\') }
  if ($uv -notmatch '^[A-Za-z]:\\.*uv\.exe$' -or !(Test-Path -LiteralPath $uv -PathType Leaf)) { throw 'Windows uv.exe required' }
  function Read-ExistingPath($prompt) {
    (Resolve-Path -LiteralPath ((Read-Host $prompt).Trim().Trim('"'))).Path
  }
  $root = Read-ExistingPath '撮影ルート'
  $cal = Read-ExistingPath '右欄校正JSON'
  $sheet = Read-ExistingPath '61曲候補表JSON'
  $parent = Read-ExistingPath '作業親フォルダ'
  if (!(Test-Path -LiteralPath $parent -PathType Container)) { throw 'Directory required' }
  $base = Join-Path $parent ('PR B 比較 ' + [guid]::NewGuid().ToString('N'))
  $old = Join-Path $base '旧版'
  $new = Join-Path $base '新版'
  $run = Join-Path $base '比較結果'
  git fetch --no-tags https://github.com/dj-kata/sdvx_helper.git refs/heads/codex/select-review-b
  if ($LASTEXITCODE) { throw 'fetch failed' }
  $head = git rev-parse FETCH_HEAD
  if ($LASTEXITCODE -or $head -ne $expected) { throw 'review HEAD mismatch' }
  git merge-base --is-ancestor 808c8ca2f8c12f25d7afbf520943b745c0ba7be2 $head
  if ($LASTEXITCODE) { throw 'main not integrated' }
  New-Item -ItemType Directory -Path $base | Out-Null
  git worktree add --detach "$old" 9a7836fc1254d191f93b0b64edf49b751fbdc42e
  if ($LASTEXITCODE) { throw 'baseline checkout failed' }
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
    & $uv run --isolated --locked --no-env-file --python 3.12 python -B -m tools.select_compare "$root" "$cal" "$old" "$run" --sheet "$sheet" --require-v3
    if ($LASTEXITCODE) { throw 'comparison failed' }
    Write-Host "比較結果: $run"
    Get-Content -LiteralPath (Join-Path $run 'summary.json') -Encoding UTF8
  } finally { Pop-Location }
}
```

## 結果の確認（ここで一旦停止）

表示された「比較結果」直下を確認します。CSVは直前の段階との差分です。

|段階|内容|確認先|
|---|---|---|
|1|旧処理＋旧v2|old/proposals.json|
|2|旧処理＋現v3|master.csv、master/proposals.json|
|3|B＋現v3|current.csv、current/proposals.json|
|4|候補表を未承認で仮取込|manual.csv、summary.json の import / after_import|

想定は1,895曲、7,017撮影、重複を除く7,015曲枠。右欄未照合0と無効撮影の有無を別々に確認します。部分評価の件数は全件の固定目標ではありません。比較だけではGUI台帳を作成しません。本人の比較確認が済むまでGUI承認・登録に進みません。確認後は同じ新版worktree・同じ入力・current/proposals.jsonと新規のreview先で[レビュー手順](select_review.md)へ進みます。

- `old` は旧処理と旧マスタ、`master` は旧処理と現マスタ、`current` は B と現マスタです。
  毎回撮影元・5画像ダイジェスト・metaの集合、校正の指紋一致を検査します。
  `summary.json` の各コミット、マスタ、提案の指紋、処理秒数、件数を記録します。
  `master.csv` と `current.csv` は直前段階との差、`manual.csv` は未承認案による差です。
  新規・消失・変更は全体上位と絞り込み後の距離、根拠、競合元に戻って確認します。
- `pre_import_labels` だけが候補表を使った取込前の評価です。不一致・対象外は無効として分離します。
  `before_import` と `after_import` は検証用の一時的な台帳で比較します。0根拠の通常一括対象は直接提案です。
  未確定グループは実際の曲数とは限りません。全枠未提案曲数は撮影ログとALL順でも突合します。
  7,017撮影、7,015曲枠、右欄未照合0の前提を確認し、誤選択や未説明の差があれば登録を止めます。
- GUIでは別途「複数曲一覧・候補取込」から同じ表を読み、個別指定、異曲近接、重複、
  1枠推定と2枠推定、実機のみ3枠、曲名が変わる譜面を確認します。
  画面外を含む全選択・部分除外・取消・再開・詳細復帰と、起動・スクロール・保存時の時間と
  タスクマネージャーのメモリを記録します。合成試験と実画像で作業先を共有しません。
- 本人確認後だけ、[手順](select_review.md)で新規先に書き出し、[隔離登録](select_register.md)と
  台帳での再読込を確認します。旧登録への追記は撤回になりません。比較結果と表、原本、作業先はすべて私用です。
