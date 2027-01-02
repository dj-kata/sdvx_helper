# PR D：所有者による独立評価（日本語版・Spout）

評価CLIの --addon は通常起動の設定とは別。検証済みv4から取り出した内側addon原本を指定する。統合後の固定HEADで plan を新規作成し、旧 truth・rules の直接転用は禁止。下記の照合移行のみ可。

正式承認・マージ・配布はまだ行わない。通常アプリを終了し、固定HEADの試験専用チェックアウトと空のローカル作業先を使う。既存DB、設定、登録原本、承認下書きはコピー先にも書き戻さない。撮影は[既存収集手順](select_collection.md)に従い、異常時はF9。個人画像、校正、承認履歴、ログをGitHubに掲載しない。

## #107 への移行（旧手順より優先）

#106 の登録台帳は補助評価にのみ使用する。旧評価の出力を上書きしない。指定版の別クリーンcloneで、Windows版uv・PowerShell 5.1を使用。通常アプリは閉じる。失敗時は停止し、原本を修正せず、新規の出力名でその段階から再試行する。個人パス、画像、正解表、計測ログ、台帳、候補は公開禁止。

### 入力の固定

以下はWindowsでリポジトリ直下から実行。WUVの指定は下記1節を参照。作業親は既存データ・Gitツリーと分離。旧版はfc479d0の履歴が必要。標準出力のバイナリリダイレクトは使わない。

~~~powershell
$ErrorActionPreference='Stop'
$env:GIT_PAGER='cat'
$w=Join-Path (Read-Host '作業親') ('eval-'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $w | Out-Null
$oldAddon=Join-Path $w 'old.json'
$addon=Join-Path $w 'new.json'
function Run-D {
  & $uv run --isolated --locked --python 3.12 python -B -u @args
  if ($LASTEXITCODE -ne 0) { throw 'STOP: 入力と出力先を確認' }
}
Run-D -m tools.select_independent leave-out --help
$extract=@'
import sys,subprocess,pathlib
from src.musiclist_v4 import verify,digest
from src.select_hybrid import OLD_ADDON,NEW_ADDON
file='resources/musiclistv4.sdvxh'
old=verify(subprocess.check_output(['git','show','fc479d06735c49605549281eff20d07ac9ce97cd:'+file]))
new=verify(pathlib.Path(file).read_bytes())
assert old.sha=='a53c96f0d9a02fafd04e6616bcd7f349944cead013890d9ad1cc7b8e3aa88a5e'
assert new.sha=='9c1869315e296c5959affd92ccfc10b5dd564bb04fd8d55ba629512132f04547'
assert old.v3==new.v3==pathlib.Path('resources/musiclistv3.sdvxh').read_bytes()
for item,name,expected in zip([old,new],sys.argv[1:],[OLD_ADDON,NEW_ADDON],strict=True):
    assert item.approval is None and digest(item.addon)==expected
    with open(name,'xb') as f: f.write(item.addon)
    print(expected,item.counts)
'@
Run-D -c $extract $oldAddon $addon
Run-D -m tools.select_independent leave-out --addon $addon --out "$w\registered"
~~~

### 旧ラベル移行と確認

旧校正・本試験の各撮影ルートはT1の親。旧ALLは7,017件、decisions.jsonと同じ場所に対応export.jsonが必要。旧1,886通常曲＋9例外曲の範囲を本人が確認したときだけ --confirm-old-scope を指定。新規54通常曲の文字は旧集合から確定できない。所有範囲の証言を機械判定では代替できない。不確かな場合は別途新規prepareで目視する。

~~~powershell
$historyD=Read-Host '旧ALLルート'
$decisionsD=Read-Host '旧ALL decisions.json'
$calD=Read-Host '校正JSON'
$practiceRoot=Read-Host '旧校正ルート'
$practicePlan=Read-Host '校正 plan.json'
$practiceTruth=Read-Host '校正の目視済み truth.json'
$rulesD=Read-Host '旧rules.json'
$newD=Read-Host '本試験ルート'
$oldPlan=Read-Host '本試験 plan.json'
$oldSHA=Read-Host '当時控えた本試験plan SHA256'
$finalTruth=Read-Host '本人の最終保存済み truth.json'
$migration=Join-Path $w 'migration'
if ((Read-Host '両撮影は旧所持範囲内で最終保存を確認済み YES') -cne 'YES') { throw 'STOP' }
Run-D -m tools.select_migrate --reference-addon $oldAddon --addon $addon --history $historyD --decisions $decisionsD --calibration $calD --practice-root $practiceRoot --practice-plan $practicePlan --practice-truth $practiceTruth --rules $rulesD --root $newD --plan $oldPlan --plan-sha $oldSHA --truth $finalTruth --confirm-old-scope --out $migration
$plan="$migration\final\plan.json"
$planSHA=(Get-FileHash -LiteralPath $plan).Hash.ToLowerInvariant()
$reviewed=Join-Path $w 'reviewed'
Run-D -m tools.select_independent review --addon $addon --root $newD --history $historyD --plan $plan --plan-sha $planSHA --truth "$migration\final\migrated.json" --out $reviewed
~~~

使用時のみ旧 --all-order を同じ入力で追加。旧sealはmetaの内容と5画像の画素を検査し、今回から元バイトも固定。旧判断の本人性は署名では保証しない。
practice/changes.jsonで停止した場合は同じreviewをpracticeのルート・plan・migrated.jsonで行い、元の目視結果と同一の場合のみ --reviewed-practice に再確認したtruth.jsonを指定して別の移行先で再実行する。校正だけで再fit。本試験の結果を校正に使わない。migration.jsonの件数・旧新キー・理由・T3区分を確認。旧手動を候補で置き換えない。seed-only.jsonは移行結果ではない。
旧34譜面は実機「例外見本対象」。追加の24枠は全実機確認するか、未所持ならGUIの一覧を確認して一括指定。全件実機経路は以下のJPEG段階を省略し、$extra=@() とする。未所持は枠なしでも実機合格でもない。

### 限定経路：登録時の切り出しを使用

~~~powershell
$supplement=Join-Path $w 'supplement'
Run-D -m tools.select_supplement --root (Read-Host '協力者用 captures') --csv (Read-Host 'review.csv') --calibration (Read-Host '登録時の右欄校正JSON') --ledger (Read-Host 'reuse.json') --export (Read-Host '実写のexport.json') --old-addon $oldAddon --addon $addon --out $supplement
$extra=@('--supplement',$supplement)
~~~

results.jsonの6曲各NOVでshared_c・title_required・誤採用0、静的最小距離23/42/66/74/86/102/118を確認。登録JPEG由来の補助資料であって独立評価ではない。未撮影18枠・個別曲名や追加通常198枠の実機動作は保証しない。

### 正式評価・候補・別途承認

~~~powershell
$original=@('--root',$newD,'--plan',$plan,'--truth',"$reviewed\truth.json",'--plan-sha',$planSHA,'--addon',$addon)+$extra
Run-D -m tools.select_independent run @original --out "$w\result"
~~~

下記3節の基準と[T5/T6](select_transition.md)を確認。実施者とメモをnotesに記載し確認した項目だけtrueにする。限定では未所持一覧とJPEG6件を、全件経路では実機58件を確認する。checks.jsonはUTF-8 BOMなし。候補・承認の両段階で同じ原本を必要とする。

~~~powershell
$proof=$original+@('--report',"$w\result",'--checks',"$w\result\checks.json")
Run-D -m tools.select_independent candidate @proof --out "$w\candidate"
~~~

候補は無効。ここで停止。本人による別のレビュー後のみ、approve に @proof、--review "$w\candidate"、--reviewed-sha と本人照合した評価SHA、--out と未使用の出力先を指定。承認はaddon原本に束縛し、承認同梱後に変わるv4全体のSHAでは判定しない。照合用ハッシュは電子署名ではない。


---

以下は新規収集の基本手順。#107では上記の原本指定と追加確認を優先する。

## 1. 事前準備（Windows PowerShell 5.1）

試験専用チェックアウトのルートから実行。WUVだけを設定した .env を用意。旧撮影の固定コピー、#100で確定した同じ相対パス構成の decisions.json、校正JSON（参照画像込み）、同じ登録の addon.json を使う。v3はチェックアウト内に固定。以下の入力はすべて絶対パス。作業親はリポジトリや入力と重ねない。

```powershell
$ErrorActionPreference = 'Stop'
$sha = (Read-Host 'レビューHEAD').Trim()
if ((git rev-parse HEAD) -ne $sha -or (git status --porcelain --untracked-files=no)) { throw 'checkout' }
$u = @(Get-Content .env -Encoding UTF8 | Where-Object { $_ -match '^WUV=' })
if ($u.Count -ne 1) { throw 'WUV' }
$uv = $u[0].Substring(4).Trim().Trim('"').Trim("'")
if ($uv -match '^/mnt/([a-zA-Z])/(.+)$') { $uv = $Matches[1] + ':\' + $Matches[2].Replace('/','\') }
if ($uv -notmatch '^[A-Za-z]:\\.*uv\.exe$' -or !(Test-Path -LiteralPath $uv -PathType Leaf)) { throw 'Windows uv.exe' }
$a = Read-Host 'addon.json'
$h = Read-Host '旧撮影ルート'
$d = Read-Host 'decisions.json'
$cal = Read-Host '校正JSON'
$w = Join-Path (Read-Host '作業親') ('eval-' + [guid]::NewGuid().ToString('N'))
$new = Join-Path $w 'captures'
New-Item $new -ItemType Directory -Force
function EvalD {
  & $uv run --isolated --locked --python 3.12 python -B -u -m tools.select_independent @args --addon $a
  if ($LASTEXITCODE -ne 0) { throw 'STOP（出力がある場合はblockersを確認）' }
}
EvalD targets --out "$w\list"
EvalD leave-out --out "$w\registered"
```

list/charts.json は正式譜面キー→曲名・枠・レベル・登録有無・試験群。leave-out は登録ハッシュだけのT4、誤採用0を確認（数十秒〜数分）。別撮影のT4とは別。撮影前に対象と試験条件を固定。判定条件を変更したら今回の画像は校正扱いとし、最終評価は新しい別撮影にする。

## 2. 正解表：校正と本試験を分ける

64桁のキーは入力しない。次の関数は上のPowerShellに続けて定義する。作業先は毎回**新規**。親フォルダに撮影、登録、校正、Git作業先を含めない。実機の照合対象にジャケット判定値を使わない。判断は本人が左右の文字、アーティスト、全レベル列、右欄を照合する。

```powershell
function Make-Labels($rootPath,$labelDir,[string[]]$extra) {
  EvalD prepare --root $rootPath --history $h --decisions $d --calibration $cal --out $labelDir @extra
}
function Review-Labels($rootPath,$labelDir,$priorDir,$nextDir) {
  $plan = Join-Path $labelDir 'plan.json'
  $id = (Get-FileHash -LiteralPath $plan).Hash.ToLowerInvariant()
  EvalD review --root $rootPath --history $h --plan $plan --plan-sha $id --truth (Join-Path $priorDir 'truth.json') --out $nextDir
}
```

### 2a　事前校正（任意・正式評価には使わない）

過去の100曲の新旧撮影を混ぜず、All-100-49224a68 / 567aafd9 / 783b273d のZIPから各試行を別々に、新規の practice/T1/A、B、C 以下へ展開。まず1試行でもよい。比較元は旧ALLの所有者確認済みdecisionsと撮影。過去の代理ラベル・判定ログは使わない。撮影ID・時刻が登録原本と重なる試行は使えない。フレームごとに5枚とmeta.jsonのあるchart_*だけを対象にし、別の撮影は混在させない。

```powershell
$practice = Join-Path $w 'practice'
New-Item -ItemType Directory -Path "$practice\T1" -Force
# ここで各ZIPをコピー先に展開する。例: Expand-Archive -LiteralPath $zipA -DestinationPath "$practice\T1\A"
Make-Labels $practice "$w\pilot" @('--practice')
Get-Content -Raw -Encoding UTF8 "$w\pilot\coverage.json"
Review-Labels $practice "$w\pilot" "$w\pilot" "$w\p1"
# 途中で閉じた場合だけ（以後は $reviewed を最後の作業先にする）
$reviewed = "$w\p1"
# Review-Labels $practice "$w\pilot" $reviewed "$w\p2"
# $reviewed = "$w\p2"
$pidHash = (Get-FileHash "$w\pilot\plan.json").Hash.ToLowerInvariant()
EvalD calibrate --plan "$w\pilot\plan.json" --plan-sha $pidHash --truth "$reviewed\truth.json" --out "$w\fit"
```

校正では全件を目視する。本人が確認したT1だけで、各枠50種類以上が高信頼・誤対応0となる文字用の条件を探す。全曲の参照を絞らず、各曲の最良画像で異曲次点を求める。3領域各0.93以上、平均0.97〜0.999・差0.01〜0.05の離散探索。これは校正用候補であり16×16採否閾値ではない。該当なしなら非ゼロ終了しrules.jsonは出ない。近似は候補表示のみで進める。旧方式・新版の件数、最小・中央値の差、保留理由はfit/comparison.json、行別はcomparison.csv。first_song_correctは曲首位一致であって自動確定数ではない。校正内の結果は独立精度ではない。新しい試行を用いて別途検証する。

### 2b　新規撮影と本試験（目安：撮影・目視合わせて1〜3時間）

- T1は過去3回と異なるALL範囲100曲程度。各枠50種類以上、足りなければ別範囲を追加。例：
  `./tools/Collect-Select.ps1 -Mode All -Count 100 -Calibration $cal -Out "$new\T1\set1"`。旧撮影からの転用禁止。
- T2は charts.json の test=T2。重点11曲の全表示枠を実画面で確認。初版のウサテイAPPENDはv3にあるがaddon未登録。表示されたら保留を確認し、表示されなければその旨を記録。登録40枠必須。SH Style の第4枠は CODYYYYYY 表示でも SH Style の正式キー（幻想郷版と別）。Enchant&#233; はBEST有無、Erlung・Trill auf Gは表示変動も確認。
- T3は test=T3 の9曲34譜面候補。shared_a/b 各12、no_image 10。例外名と単なる距離超過を区別。T2・T3は各曲の先頭で `./tools/Collect-Select.ps1 -Mode All -Count 1 -Calibration $cal -Out "$new\T2\song01"` のように毎回別の出力先を使う。任意のT4追加分は未登録かつv3にある通常譜面のみ、同様にT4以下へ。各撮影の chart_... と元のmeta.json・5枚を保持。
- 全枠を再撮影しても同じPNG自体は問題ない。同一撮影の改名コピーは不可。ID・撮影時刻の重複、入力不整合は停止。余分なファイルを混ぜない。

```powershell
$extra = @()
if (Test-Path "$w\fit\rules.json") { $extra = @('--rules',"$w\fit\rules.json") }
Make-Labels $new "$w\labels" $extra
$planSHA = (Get-FileHash "$w\labels\plan.json").Hash.ToLowerInvariant()
Get-Content -Raw -Encoding UTF8 "$w\labels\coverage.json"
Review-Labels $new "$w\labels" "$w\labels" "$w\review1"
$reviewed = "$w\review1"
# 再開する場合だけ。同じplanで出力先だけ変える。
# Review-Labels $new "$w\labels" $reviewed "$w\review2"
# $reviewed = "$w\review2"
```

旧原本照合は数分〜十数分、100件ごとに進捗を表示。T1だけ先に別出力先でprepareしてもよい。全試験揃うまで候補発行不可。coverage.jsonはT1のtotal、完全一致必要条件exact_in_reference、旧自動old_auto、新自動proposed_auto、目視残visual、共通処理と追加照合の時間。未目視は精度未確認。comparison.csvは候補・次点・差・保留理由。任意で --all-order に本人が検証したALL順の正式曲キー配列JSONを指定（校正・本試験で同一）。登録順はALL順と仮定しない。補助順序は同一試行内で近い時刻の高信頼同曲・次曲の確認にだけ使い、飛びや重複は保留、順序で空欄補完しない。未指定はnot_verified。

画面は保留を先に表示。上段の撮影IDと実測列を確認し、下の候補の各枠を選ぶと、左に新撮影、右に既確認見本（別枠ならその枠を表示）。候補外は曲名・アーティスト・枠で検索。右欄と数字だけを見せ、タブの明るさ・ジャケットは出さない。判断できれば「選択した1枠を目視確定」、曖昧なら「保留」。自動分も選び直せる。各操作を新しい作業先のtruth.jsonに保存。確認中は元資料を固定し、plan.json・truth.jsonを直接編集しない。旧形式は新しい作業先で既撮影から再prepare。別planの判断は移植しない。正式T1と校正用の重複・試行混在を避ける。

T2/T3は全行目視。T3候補は画面下でも**1譜面ずつ**「例外見本対象」「実機にある未登録」「実機に枠なし」を明示。曲名は対象候補の手がかりであって全枠の証明ではない。前2種は対応撮影が必要。未操作を「枠なし」にしない。初版の34件は全件確認する。通常登録がある同曲別枠はT3ではない。見本に一致した保留と距離超過などによる保留を別集計し、見本対象なのに未検出なら要調査。

```powershell
# 所有者の事前確認用。rules・plan・画像・撮影ID・下書きは同梱しない。
$stats = @("$w\labels\coverage.json")
if (Test-Path "$w\fit\comparison.json") { $stats += "$w\fit\comparison.json" }
Compress-Archive -LiteralPath $stats -DestinationPath "$w\coverage.zip"
```

## 3. 一括実行・回収

```powershell
EvalD run --root $new --plan "$w\labels\plan.json" --truth "$reviewed\truth.json" --plan-sha $planSHA --out "$w\result"
```

目安1〜5分。T1全件は通常の同枠照合と正解曲全枠を外したT4を別々に実施。例外・未登録は通常分母の外。各枠50種類以上、通常正解99%以上（保留含む分母）、誤採用0、T2登録分全正解、T3/T4全保留、照合P95 5ms以内を確認。統計的な誤認率保証ではない。非ゼロ終了・blockersあり・未確認は合格ではない。再試験は毎回新しい出力名を使う。異常停止時は候補を発行しない。

result の evaluation.json（版・SHA・条件・集計）、evaluation.csv（撮影別）、issues.csv（保留・不一致・不明、expected_holdは想定保留）、leave_out.csv（登録ハッシュT4）、checks.json を確認。T5/T6は別記の隔離試験を実施し、checks.json は確認できた項目のみ true、notes に実測・目視結果、試験条件、未確認事項を記載。T5ログは個人情報に注意。未完了・不合格時も結果を返し、古い候補は使わない。

```powershell
Compress-Archive -LiteralPath "$w\result" -DestinationPath "$w\review.zip"
```

review.zip の内容を確認し、非公開で共有。画像、登録済みデータ、秘密情報は含めない。最終判定はC統合後の同一条件で行う。全試験合格時のみ次を実行。再照合で数分を見込む。

```powershell
EvalD candidate --root $new --plan "$w\labels\plan.json" --truth "$reviewed\truth.json" --plan-sha $planSHA --report "$w\result" --checks "$w\result\checks.json" --out "$w\candidate"
```

candidate/evaluation.json と approval.candidate.json を別途非公開で共有。承認候補は本番で無効。**ここで停止**。本人が対象レポートを確認し明示承認した後だけ、同じ入力に対し approve サブコマンドの --review に candidate フォルダ、--reviewed-sha に最終レポートSHA、--out に未使用フォルダを渡し対話確認する。生成と組込みは別。再評価時は旧候補を破棄し、添付したレポートのSHAも必ず照合する。
