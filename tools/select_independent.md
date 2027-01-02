# PR D：所有者による独立評価（日本語版・Spout）

正式承認・マージ・配布はまだ行わない。通常アプリを終了し、固定HEADの試験専用チェックアウトと空のローカル作業先を使う。既存DB、設定、登録原本、承認下書きはコピー先にも書き戻さない。撮影は[既存収集手順](select_collection.md)に従い、異常時はF9。個人画像、校正、承認履歴、ログをGitHubに掲載しない。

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

## 2. 新規撮影と正解（目安：撮影・目視合わせて1〜3時間）

- T1は過去3回と異なるALL範囲100曲程度。各枠50種類以上、足りなければ別範囲を追加。例：
  `./tools/Collect-Select.ps1 -Mode All -Count 100 -Calibration $cal -Out "$new\T1\set1"`。旧撮影からの転用禁止。
- T2は charts.json の test=T2。重点11曲の全表示枠を実画面で確認。初版のウサテイAPPENDはv3にあるがaddon未登録。表示されたら保留を確認し、表示されなければその旨を記録。登録40枠必須。SH Style の第4枠は CODYYYYYY 表示でも SH Style の正式キー（幻想郷版と別）。Enchant&#233; はBEST有無、Erlung・Trill auf Gは表示変動も確認。
- T3は test=T3 の9曲34譜面。shared_a/b 各12、no_image 10。例外名と単なる距離超過を区別。T2・T3は各曲の先頭で `./tools/Collect-Select.ps1 -Mode All -Count 1 -Calibration $cal -Out "$new\T2\song01"` のように毎回別の出力先を使う。任意のT4追加分は未登録かつv3にある通常譜面のみ、同様にT4以下へ。各撮影の chart_... と元のmeta.json・5枚を保持。
- 全枠を再撮影しても同じPNG自体は問題ない。同一撮影の改名コピーは不可。ID・撮影時刻の重複、入力不整合は停止。余分なファイルを混ぜない。

```powershell
EvalD prepare --root $new --history $h --decisions $d --calibration $cal --out "$w\labels"
$planSHA = Read-Host '表示されたplan SHA-256'
```

旧原本突合は数分〜十数分。100件ごとに件数を表示。plan.json は固定。truth.json だけ編集し、nullの値に charts.json の正式キーを引用符付きで記入。T1の自動対応は過去承認済み撮影の左右曲名・アーティスト領域の一致、レベル一覧、右欄の枠・レベル独立判定がそろった場合のみ。圧縮差や文字アニメーションで手作業が多い場合は plan.json の suggestions_only（文字だけの近似上位3曲、確定根拠ではない）を参照。候補が少ない場合も未確定を消さず、ALL順・実表示を照合。T2/T3は必ず目視。同名・別名・曖昧な対応をジャケットやタブ最大値で決めない。正解不明はnullのまま。各撮影IDは変更・削除しない。

## 3. 一括実行・回収

```powershell
EvalD run --root $new --plan "$w\labels\plan.json" --truth "$w\labels\truth.json" --plan-sha $planSHA --out "$w\result"
```

目安1〜5分。T1全件は通常の同枠照合と正解曲全枠を外したT4を別々に実施。例外・未登録は通常分母の外。各枠50種類以上、通常正解99%以上（保留含む分母）、誤採用0、T2登録分全正解、T3/T4全保留、照合P95 5ms以内を確認。統計的な誤認率保証ではない。非ゼロ終了・blockersあり・未確認は合格ではない。再試験は毎回新しい出力名を使う。異常停止時は候補を発行しない。

result の evaluation.json（版・SHA・条件・集計）、evaluation.csv（撮影別）、issues.csv（保留・不一致・不明、expected_holdは想定保留）、leave_out.csv（登録ハッシュT4）、checks.json を確認。T5/T6は別記の隔離試験を実施し、checks.json は確認できた項目のみ true、notes に実測・目視結果、試験条件、未確認事項を記載。T5ログは個人情報に注意。未完了・不合格時も結果を返し、古い候補は使わない。

```powershell
Compress-Archive -LiteralPath "$w\result" -DestinationPath "$w\review.zip"
```

review.zip の内容を確認し、非公開で共有。画像、登録済みデータ、秘密情報は含めない。最終判定はC統合後の同一条件で行う。全試験合格時のみ次を実行。再照合で数分を見込む。

```powershell
EvalD candidate --report "$w\result" --checks "$w\result\checks.json" --out "$w\candidate"
```

candidate/evaluation.json と approval.candidate.json を別途非公開で共有。承認候補は本番で無効。**ここで停止**。本人が対象レポートを確認し明示承認した後だけ、同じ入力に対し approve サブコマンドの --review に candidate フォルダ、--reviewed-sha に最終レポートSHA、--out に未使用フォルダを渡し対話確認する。生成と組込みは別。再評価時は旧候補を破棄し、添付したレポートのSHAも必ず照合する。
