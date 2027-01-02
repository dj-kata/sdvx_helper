# 協力者画像の候補取込・同曲別枠への流用（Windows PowerShell 5.1）

PR A は登録支援まで。**今回は手順2で停止**。手順3以降は本人の別判断を受けた後の PR B 用。通常アプリを終了し、正常なローカルドライブで実行。共有、同期、リポジトリ内の作業は禁止。入力原本は変更せず、作業用コピーだけを使う。新規先のみ。途中で失敗したら以降は実行しない。

## 1. 準備

固定HEADの専用チェックアウト直下で、同じPowerShellを使う。Git、Windows版uv（.env の WUV= に引用符なしのWindows版uv.exe絶対パス）、展開済み資料、所有者の right-v2.json と全参照画像（相対配置を維持）、新規作業先の親が必要。通常の .venv は使わない。READMEとindex画像を先に見て、CSVが同梱版であることを確認。元JPEG名や番号は帰属根拠にしない。

```powershell
$ErrorActionPreference = 'Stop'
$u = @(Get-Content .env -Encoding UTF8 | Where-Object { $_ -match '^WUV=' })
if ($u.Count -ne 1) { throw 'WUV' }
$uv = $u[0].Substring(4).Trim().Trim('"')
if ($uv -notmatch '^[A-Za-z]:\\.*uv\.exe$' -or !(Test-Path -LiteralPath $uv -PathType Leaf)) { throw 'Windows uv required' }
function RunPy {
    & $uv run --isolated --locked --python 3.12 python -B @args
    if ($LASTEXITCODE -ne 0) { throw 'STOP' }
}
$inDir = (Resolve-Path -LiteralPath (Read-Host '展開先（review.csv のあるフォルダ）')).Path
$root = Join-Path $inDir 'captures'
$csv = Join-Path $inDir 'review.csv'
$cal = (Resolve-Path -LiteralPath (Read-Host 'right-v2.json')).Path
$w = Join-Path (Resolve-Path -LiteralPath (Read-Host '独立した作業親')).Path ('review-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path "$w\base" -Force | Out-Null
$addon = "$w\base\addon.json"
Write-Host $w
@'
from pathlib import Path
from src.musiclist_v4 import verify, digest
import sys
b = verify(Path("resources/musiclistv4.sdvxh").read_bytes())
if b.v3 != Path("resources/musiclistv3.sdvxh").read_bytes():
    raise SystemExit("STOP: v3 mismatch")
print(b.sha, digest(b.v3), digest(b.addon), b.counts, b.exceptions)
with Path(sys.argv[1]).open("xb") as f:
    f.write(b.addon)
'@ | & $uv run --isolated --locked --python 3.12 python -B - $addon
if ($LASTEXITCODE) { throw 'v4' }
if ((Get-FileHash -LiteralPath $addon).Hash -ne '04ebfe88f104af4b19b490a86a19e95437d878c9f7d4d6d826bc2f6d713271ff') { throw '基準版を再確認' }
```

この指紋は今回の基準版だけの検収値。baseフォルダは読取専用の入力扱い。初版の通常6,981、例外3群。配布v4・承認は更新しない。

## 2. 再解析と未承認の候補作成

```powershell
$report = "$w\analysis\proposals.json"
$work = "$w\work"
$export = "$w\export"
$common = @('--root',$root,'--report',$report,'--csv',$csv,'--calibration',$cal,'--addon',$addon)
$gui = @($root,$report,$work,'--calibration',$cal,'--addon',$addon,'--condition','jp','--contributor-csv',$csv)
RunPy -m tools.select_propose $root "$w\analysis" --calibration $cal --addon $addon --condition jp
RunPy -m tools.select_contributor @common --out "$w\table"
```

inventory.json は実写と未撮影の区分表。candidates.json は読取済みの通常実写のみ。schema 2 / external_jpeg でのみメタなしの実ファイル5枚を許し、all_no はCSV行番号（撮影順ではない）。JPEGの原本指紋は追跡用で元JPEG自体の一致は検証しない。照合失敗時はCSV行番号と理由、proposals.jsonの該当sourceを確認。CSV値を実測値に代用しない。入力や校正を直す場合は新規作業先で最初から。

### 2a. 台帳不整合と読取保留を分ける

- 台帳不整合は停止。CSVに現れる各曲の全実在枠をマスタと突き合わせる。通常・共通とも、未撮影や意図的に流用しない枠も削らず、後者は手順4の --exclude で指定。欠落は行番号なしで曲名・枠・正式キーを表示。曲ごとCSVと画像から抜けた場合は検出できないため元の対象曲一覧とも照合する。原本欠損・改変、不正meta、重複も停止。
- 読取保留は候補生成成功でも**統合不可**。共通実写の表示件数は読取済みのみ。全件保留でも holds.json は残る。以下で全件の理由と左右の実測を確認する。

```powershell
$holds = @(Get-Content "$w\table\holds.json" -Encoding UTF8 -Raw | ConvertFrom-Json | ForEach-Object { $_ } | Where-Object { $null -ne $_ })
Write-Host "読取保留:" $holds.Count
foreach ($r in $holds) {
    Write-Host $r.line $r.source $r.song $r.slot ($r.hold.reasons -join ',')
    $r.hold.expected | ConvertTo-Json -Depth 5
    $r.hold.measured | ConvertTo-Json -Depth 8
}
```

左 level_status の blank は空欄。uncertain / partial / uncalibrated は読取不能で、空欄ではない。右 right_check の status / reason / matched_slot / matched_level と各部の詳細を確認する。診断を編集・削除しても再計算される。読取保留と流用一覧の held（未撮影の本人確認待ち）は別。

**ここで停止。以下は本人が実データ確認を開始するときだけ。**

## 3. GUIで実写だけを確認

```powershell
RunPy -m tools.select_review @gui
# 保存して閉じた後、再開する場合だけ
# RunPy -m tools.select_review @gui --resume
```

上記 $gui の --contributor-csv を初回・再開とも必ず付ける。候補表の取込前でもCSVから読取保留を確認する。候補が空なら先に入力と校正を点検する。

- **読取保留行**：閲覧・保留・却下・再撮影指定は可能。個別の通常承認、追加見本（example）、直接・推定・手動案の一括承認は不可。曲・枠を訂正しても撮影元の保留は解除されない。
- **正常行**：従来の条件で確認・承認できる。Ctrl+S で下書きを保存し、--resume で再開できる。後から保留が判明した場合は以前の判断を残すが、登録には使えない。
- **登録用書き出し**：未操作・却下・再撮影を含め読取保留が1件でも残ればセッション全体を停止。正常行だけの部分出力もなく、export.json と decisions.json は生成しない。下書き保存とは別。以前の成功出力は書き換えないが、当該入力の保留判明前に作った出力を登録に使わない。
- 保留件数が0になるまで手順4以降には進まない。右欄校正・参照画像・入力を確認し、手順1で新しい $w を作り直して再解析する。旧判断・候補表・プレビューをコピーしない。holds.json の編集・削除や --exclude は解除操作ではない。

1. [既存GUI](select_review.md)で「複数曲一覧・候補取込」→「候補表を読む」から table 内の candidates.json。原本と候補表を移動しない。一致済みは保持、取込だけでは未承認。今回の通常97は候補数であり自動承認数ではない。
2. 画像・左右曲名・アーティスト・難易度・全レベルと第4枠空欄を確認。既存提案と「手動案」を分けてチェックし「一括承認…」。競合・個別確認は詳細へ。未解決なら停止。
3. 共通絵は通常一括に入れない。inventory の shared=true の実写を各々詳細で確認し、必要なら曲・枠を訂正して保留、正式キーを確認して「追加見本」と理由を記録。Ctrl+S、終了。未撮影には判断を作らない。
4. 書出しは未使用先。通常は全実写の安定通常承認、共通は全実写の個別 example が必要。1つの共有グループのみを対象とし、別グループ・異なる条件の画像は混ぜない。

```powershell
RunPy -m tools.select_review @gui --resume --export $export
```

## 4. 一覧生成 → 本人確認（まだ流用しない）

```powershell
$review = @('--work',$work,'--export',$export,'--group','shared_c')
$omit = @()
# 除外例：対象の target.line が 15 と 23 の場合のみ
# $omit = @('--exclude','15','--exclude','23')
$previewDir = Join-Path $w ('preview-' + [guid]::NewGuid().ToString('N'))
RunPy -m tools.select_contributor @common @review @omit --out $previewDir
$p = Join-Path $previewDir 'preview.json'
$id = (Get-FileHash -LiteralPath $p).Hash.ToLowerInvariant()
$plan = Get-Content -LiteralPath $p -Raw -Encoding UTF8 | ConvertFrom-Json
$plan.counts
$plan.exceptions | ConvertTo-Json -Depth 8
$plan.near | ConvertTo-Json -Depth 6
$plan.rows | Select-Object @{n='行';e={$_.target.line}}, @{n='曲';e={$_.target.song}}, @{n='元';e={$_.origin.slot}}, @{n='先';e={$_.target.slot}}, @{n='Lv';e={$_.target.level}},status | Format-Table -AutoSize
```

元の撮影・正式キー・digest・値と全対象を preview.json で確認。流用元は同曲の通常承認済みNOVのみ。公式サイトで本人が同一絵柄を確認した先だけを残す。APPENDも同条件。旧8×8一致だけでは不可。根拠がない行は --exclude に列挙し、手順4全体を再実行。行番号はヘッダ込みのCSV行末番号。共通絵を一群と確認した場合だけ --group shared_c（共通なしなら引数対を外す）。kind=shared / condition=all / incomplete=true、approved_sources は実写のみに自動限定。共通未撮影は通常登録されない。

## 5. 実データ適用の直前で再度停止

本人が**除外以外の全行を公式サイトで確認し、内容を承認した場合だけ**次を実行。別の根拠の入力では実行不可。$id は確認した時の値のまま。実行時に再計算して置換しない。

```powershell
$out = Join-Path $w ('combined-' + [guid]::NewGuid().ToString('N'))
RunPy -m tools.select_contributor @common @review @omit --preview $p --apply $id --official-site-confirmed --out $out
$r = Get-Content "$out\reuse.json" -Raw -Encoding UTF8 | ConvertFrom-Json
$r.counts
$j = Get-Content "$out\addon.json" -Raw -Encoding UTF8 | ConvertFrom-Json
@($j.normal.PSObject.Properties.Name).Count
$j.exceptions.PSObject.Properties.Name
Get-FileHash "$out\addon.json"
```

reuse.json は私用。除外・承認・由来、近接報告、実写と流用の件数を確認。local_approvals.json は今回の実写通常のみ、exceptions.json は実写見本の出所。エラー時は新規出力を採用せず、以前の成功先を保存。再試行は同じ基準addonと新しい出力先で行う。後続の別作業では完成した addon.json を select_register の**統合元**に指定し、作業先にはしない。確定キーの照合には私用証跡も保持する。全件合格時の想定は通常7,179・例外4群。別途距離評価と例外範囲の確認が必要。今回の画像や派生値は独立評価の実績に含めない。v4生成・配布・有効化は別作業。
