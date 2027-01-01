# PR B の比較と Windows 実機確認

旧版と確定マスタで同じ収集原本・校正を読みます。比較中は収集・差し替え・校正編集を止めます。
PR A マージ後に最新 main を B へ取り込み、提案・GUI再検証・登録の参照先を
同じチェックアウトの `tools/select_capture.py` の MASTER（`resources/musiclistv3.sdvxh`）へ統一してから実施します。
統合前は B 単独での[合成デモとテスト](select_review.md)のみで、以下の `--require-v3` は停止します。
このオプションなしの開発用比較では旧版同士でも動くため、統合確認の代用にはなりません。
個人候補表の origin_master_sha256 は v2 のまま、提案・判断・addon は v3 で新規作成します。
異なる場合は停止し、承認済みの旧提案・台帳・addon を保管します。指紋の付け替えは禁止です。
比較では全段階で addon を指定しません。既存 addon との比較は同じマスタで別途行います。

## PowerShell 5.1

B のリポジトリ直下、未変更の信頼済みチェックアウトで実行します。
下の4つの入力パスを実際の絶対パスに変更してください。作業親はリポジトリ、原本、校正の外に用意します。
WUV は Windows 版 uv.exe を指定し、WSL のパスは使いません。毎回新規の作業先を使います。

```powershell
$ErrorActionPreference = 'Stop'
$uv = ((Get-Content -Encoding UTF8 .env | Where-Object { $_ -match '^WUV=' }) -split '=',2)[1].Trim().Trim('"').Trim("'")
if ($uv -match '^/mnt/' -or !(Test-Path -LiteralPath $uv -PathType Leaf)) { throw 'Windows uv.exe required' }
$root = 'D:\選曲 収集\差し替え済み\captures'
$cal = 'D:\選曲 校正\calibration.json'
$sheet = 'D:\私用\候補表.json'
$parent = 'D:\選曲 検証'
$run = Join-Path $parent ([guid]::NewGuid().ToString())
$old = Join-Path $parent ([guid]::NewGuid().ToString())
git worktree add --detach "$old" 9a7836fc1254d191f93b0b64edf49b751fbdc42e
if ($LASTEXITCODE) { throw 'baseline checkout failed' }
function Invoke-SelectReviewPython {
  & $uv run --isolated --locked --python 3.12 python -B @args
  if ($LASTEXITCODE) { throw 'review command failed' }
}
$v2 = '75ac319af635217ba3509738169b67b432d8561b168076a732624408888f6c78'
$v3 = 'fe1dd343892f43cf2c89e998251a88bba96528a0eb7326f0ace63f611a3dc072'
function Assert-Master($path,$expected) {
  if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $expected) { throw "master mismatch: $path" }
}
Assert-Master (Join-Path $old 'resources/musiclistv2.sdvxh') $v2
Assert-Master '.\resources\musiclistv2.sdvxh' $v2
Assert-Master '.\resources\musiclistv3.sdvxh' $v3
Invoke-SelectReviewPython -m tools.select_compare "$root" "$cal" "$old" "$run" --sheet "$sheet" --require-v3
Get-Content -Encoding UTF8 (Join-Path $run 'summary.json')
$report = Join-Path $run 'current\proposals.json'
$work = Join-Path $run 'review'
$common = @($root,$report,$work,'--calibration',$cal)
Invoke-SelectReviewPython -m tools.select_review @common
# 保存後に再開する場合
Invoke-SelectReviewPython -m tools.select_review @common --resume
```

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
