# 選曲ジャケットのローカル登録（PR 1）

リポジトリ直下から実行する。収集元と作業先はリポジトリ外の別フォルダーに置く。
作業先は一人ずつ分け、同時に書き込まない。信頼済みの同じ resources/musiclistv3.sdvxh を全員が使う。
通常版の出力は[shadowモード](select_shadow.md)で明示的に指定した場合に本体が読み込む。自動配布は行わない。

## Windows PowerShell での合成デモ

.env の WUV に Windows 版 uv のパスを指定する。毎回新しい一時フォルダーを使う。ここではPillowだけで動く登録用テストを実行する。全テストはプロジェクト依存を導入した環境で `python -m unittest discover -s tests` を実行する。

```powershell
$uv = ((Get-Content .env | Where-Object { $_ -match '^WUV=' }) -split '=',2)[1].Trim().Trim('"').Trim("'")
function Invoke-SelectPython { & $uv run --no-project --python 3.12 --with pillow==13.0.0 python @args
  if ($LASTEXITCODE) { throw "registration failed" }
}
Invoke-SelectPython -m unittest tests.test_select_register tests.test_pr62_review tests.test_pr62_recheck
$d = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
Invoke-SelectPython -m tests.test_select_register $d
Get-Content "$d/a_work/missing.json" -Encoding UTF8 | Select-Object -First 10
Invoke-SelectPython -m tools.select_register "$d/a" "$d/a_work" "$d/b_work/addon.json"
$first = (Get-FileHash "$d/a_work/addon.json").Hash
Invoke-SelectPython -m tools.select_register "$d/a" "$d/a_work" "$d/b_work/addon.json"
$first -eq (Get-FileHash "$d/a_work/addon.json").Hash
```

合成デモだけは別々の合成画像を先頭2キーに自動で割り当てる。各1件から統合後2件、最後は True。
DEMO ファイルでデータ版を demo に分離する。デモの作業先・画像を実登録に流用しない。

## 自分の収集分

```powershell
$root = '..\captures'
$work = '..\review'
Invoke-SelectPython -m tools.select_register $root $work
Invoke-Item "$work/review.html"
```

撮影元は相対パスでも絶対パスでも指定できる。走査時は絶対パス表記にそろえるが、
source は撮影元からの相対パスのまま。PR5で修正前の除外結果を照合できない場合は、
[再生成手順](select_review.md)を参照し、旧作業先を保管する。

1. chart_* ごとの PNG を確認する。左右の曲名、アーティスト、難易度を目視し、切替中や不明な画像は保留する。meta.json の transition、switching、in_transition が真、または stable が偽なら除外する。静止画だけで切替中を自動判定できない。収集時の重複判定で抜けた曲は対象を合わせて --force-once で再撮影する。
2. charts.json の song はマスタ辞書キー、title は正式名。第4枠は APPEND で詳細表示は null。レベルは参考情報。旧認識に依存せず、正しい譜面のキーを手で選ぶ。review.json の captures から source と画像一式の digest を転記し、作業先に decisions.json を UTF-8 で作る。

```json
{
  "chart_001": {
    "digest": "画像一式のdigest",
    "key": "charts.jsonの譜面キー",
    "status": "approved",
    "stable_normal": true
  }
}
```

3. 安定した通常画像だけに approved と stable_normal を指定する。仮割当は pending、除外は rejected、同一譜面の追加撮影は example とする。未指定は確認待ちで、キー未定なら譜面数には含めない。画像変更時は再確認する。毎回同じコマンドを再実行する。
4. review.json の missing_titles は曲名再撮影用、missing.json は通常見本の未収集分。例外は別管理で通常の承認数には入らない。counts は枠ごとの総数・承認数・残数、plan は計画用のレベル別内訳。near は異曲の距離と両キー。距離16以下を目視確認用に列挙する。認識の採用閾値ではない。

## 共通画像と No Image

作業先の exceptions.json に確認済みの安定した例外だけを記す。グループ名と表示条件には英数字、ハイフン、下線を使用する。個人情報を含めない。

```json
{
  "shared01": {
    "kind": "shared", "condition": "jp_v1",
    "songs": ["マスタ曲キーA", "マスタ曲キーB"],
    "incomplete": true,
    "approved_sources": {"chart_002": "画像一式のdigest"}
  }
}
```

shared は2曲以上。未収集候補が残るなら incomplete を真にする。no_image は songs を空にでき、曲の証拠に使わない。
複数見本を approved_sources に追加できる。同じグループで条件・対象曲・未収集フラグが一致すれば見本を統合する。
通常画像とは別に管理できる。通常登録と例外見本の距離0～16は競合（条件を問わずincompleteも含む）。距離17以上でも、approved_sources が指す追加見本の確定譜面キーは通常登録と両立しない。全枠対象と確認できた場合は全枠の見本を指定する。songsは対象枠一覧ではなく、condition=allも表示条件であって全譜面を意味しない。外部addonだけでは元見本のキーを復元できない。統合時は私用の見本と判断原本を維持して再照合する。

## 分担と統合

missing.json から担当分のキーだけを一行ずつ keys.txt に保存する。

```powershell
Invoke-SelectPython -m tools.select_register $root $work --assign '..\keys.txt'
# assignment.json だけを担当者に渡す。担当者は新規作業先で同じ確認手順を行う。
Invoke-SelectPython -m tools.select_register $root $work '..\submission\addon.json'
```

提出物は確認済み addon.json のみ。提出者の目視承認自体は機械検証できないため信頼できる提出物に限る。
UTF-8 JSON に画面、方式、マスタファイルの SHA-256、データ版 1、normal（譜面キーから64桁小文字16進値）、exceptions を保存する。
画像、パス、確認履歴は共有しない。既存出力も毎回統合するため、承認行を消しても撤回されない。
同一キー別値や異曲同値は review.json の conflicts を確認し、提出元で修正して再実行する。
失敗時は addon.json の正常版が残る。確認表は途中更新され得るので終了コードを確認する。
承認撤回、例外への再分類、マスタ更新時は旧作業先を保管し、新規作業先で必要な承認を再確認して再構築する。

## 承認の訂正と競合時の確認

- local_approvals.json は作業先専用の通常承認履歴。撮影フォルダーの相対パスごとに譜面キーと確認時の全PNGの digest を記録する。曲名画像の補完後は古い決定をいったん外して再走査し、新しい digest で再確認する。同じキーなら1件のまま、異なるキーなら停止する。別の撮影は別の相対パスに置く。配布・提出しない。同じ画像の割当変更や rejected 等への明示的な変更では、以前の承認を残したまま停止する。決定を省略しても撤回されない。別の撮影元による同曲別枠の一致は許容する。
- 訂正時は旧作業先一式を保管し、新規作業先で再走査する。正しい決定と例外だけを再確認し、外部の提出物を再統合する。誤承認を含む旧 addon.json は再投入しない。旧版などで通常登録の履歴がない場合も、手元の決定や例外を加える前に同じ手順で再構築する。
- 同じ画面・表示条件・見本でグループ名が違っても、種別、候補曲集合、未収集候補の有無が食い違えば停止する。エラーの両グループ名と kind、songs、incomplete を確認する。all はすべての地域と重なるため、地域別の定義とも照合する。別地域同士や意味の同じ再提出は共存できる。
- review.html と review.json の status は画像の判断、merged_status は割当先の今回の統合結果。承認した画像でも譜面が conflict なら reason を確認する。exceptions には画像が属する全グループを表示する。集計は今回の試行分で、競合時の addon.json は最後の正常版のまま。初回失敗時は作成されない。入力形式の不備などで集計前に停止した場合は、前回の確認表が残り得る。


## 書き込み失敗時の復旧

検証済みの次版を addon.next に置き、更新前後の出力の SHA-256 と旧履歴を addon.transaction に記録する。
履歴を更新した後、addon.next を addon.json に置き換えて確定する。置換エラー時は旧履歴を復元する。
中断やファイルロックで復元が完了しなかった場合は、ロックを解除して同じ作業先で再実行する。
起動時に一時ファイルの有無と出力の SHA-256 を照合し、未確定なら履歴を戻す。想定外の出力なら停止する。
復旧用の2ファイルは手動で移動・削除・共有しない。作業先への同時書き込みは行わない。

## 撮影のみ素材の登録用入力

PR #75 の専用 `capture-only/capture_*` は旧来の `chart_*` と異なる
ファイル名・必須証拠を持ちます。旧版で誤って通常入力にならないように
分離した形式です。旧形式への改名・変換は行わないでください。
登録用入力には、PR5で画像・曲・実在枠・観測レベルを確認して理由を記録した
個別承認だけが入ります。素材の5PNG・撮影証拠を結ぶdigestを再確認し、
対象の枠・全レベル列・承認フラグ/理由を照合します。
未確定・再撮影・無効素材や例外見本には使いません。
個別紐付け後も他枠へ値を転写しません。実際の登録は明示的な別操作です。

## 複数曲レビューの書き出し

[確認ツール](select_review.md)で新しい作業先に書き出した場合は、私用の
`export.json` と `decisions.json` を同じ場所に保管してください。登録時にマスタ・判断・
撮影指紋・実測枠と全レベル列を照合します。明確な第4枠空欄のみ先頭3枠で比較します。
`exceptions.json` の approved_sources には、対応する譜面を確認し、区分と根拠を記録した
追加見本を使います。shared の場合は songs への所属も確認します。
共通絵・無効絵を stable_normal にしないでください。通常値と例外の競合を解消できない場合は
登録を止めてください。個人用の原本、各台帳、作業ディレクトリを配布しないでください。
