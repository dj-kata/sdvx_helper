# 選曲ジャケットの目視確認・撮影台帳（PR 5）

PR 4のローカル仮提案を読み、曲単位で比較・訂正・確認する独立ツールです。
本体、OBS、外部サービスは起動しません。PySide6を採用したのは、既存依存の
ネイティブ画面で画像の原寸確認、キーボード、ダイアログ、読み取り専用のローカル
ファイルを扱え、HTMLから別のファイル書き込みサーバーを起動する必要がないためです。
モデルとファイル処理はGUIから独立し、CLIでも保存済み結果を検証できます。
[PR B の比較と実機手順](select_compare.md)も参照してください。旧提案や旧台帳の再利用はできません。

## Windows PowerShell

リポジトリ直下で実行。ユーザーの .venv はそのまま、Windows版uvの隔離環境を使用します。

```powershell
$uv = ((Get-Content .env | Where-Object { $_ -match '^WUV=' }) -split '=',2)[1].Trim().Trim('"').Trim("'")
function Invoke-ReviewPython { & $uv run --isolated --locked --python 3.12 python @args
  if ($LASTEXITCODE) { throw "review failed" }
}
```

### 合成デモ（本物の曲・画像・承認とは別）

```powershell
$d = Join-Path $env:TEMP ("sdvx-review-demo-" + [guid]::NewGuid().ToString())
Invoke-ReviewPython -m tools.demo_select_propose "$d"
Invoke-ReviewPython -m tools.select_propose "$d/captures" "$d/report" --calibration "$d/calibration.json" --synthetic-master "$d/master.json"
Invoke-ReviewPython -m tools.select_review "$d/captures" "$d/report/proposals.json" "$d/review" --calibration "$d/calibration.json" --synthetic-master "$d/master.json"
# いったん保存して終了した後
Invoke-ReviewPython -m tools.select_review "$d/captures" "$d/report/proposals.json" "$d/review" --calibration "$d/calibration.json" --synthetic-master "$d/master.json" --resume
# 保存済みの判断を別の新規ディレクトリで確認する
Invoke-ReviewPython -m tools.select_review "$d/captures" "$d/report/proposals.json" "$d/review" --calibration "$d/calibration.json" --synthetic-master "$d/master.json" --resume --export "$d/export"
Get-Content "$d/export/demo-decisions.json" -Encoding UTF8
```

デモは合成マスタ専用。例えば Synthetic A の4枠を比較し、明示チェックした
直接提案の選択・解除で1枠推定の適格性を確認し、Synthetic Cの未提案行は正しい曲・枠に訂正して保留、
切替中・欠落画像は除外。保存・再開して判断が維持されていることを確認する。
合成マスタの場合は DEMO と demo-decisions.json のみ（他に私用 export.json）。
PR1用 decisions.json を生成しない。合成画像と合成マスタを本物の収集や登録に流用しない。

### 解析と同時に確認画面を開く場合

新規の出力先と作業先を別々に指定します。合成デモでの例：

```powershell
Invoke-ReviewPython -m tools.select_propose "$d/captures" "$d/report2" --calibration "$d/calibration.json" --synthetic-master "$d/master.json" --review-work "$d/review2"
```

同一プロセスで解析結果を照合し、二度目の解析を省きます。外部ファイルや再起動時は完全解析します。
旧版の作業先は保管して別の新規先を使用してください。新しい候補と台帳を自動で合成しません。
CLIの進捗は標準エラーへ、JSONは標準出力へ出ます。中止時も確定済みの出力は残ります。
変更時のみ60秒ごとにCtrl+Sと同じ下書き保存を試みます。確認ダイアログ中や処理中は延期します。
原本変更が見つかった場合は未検証のまま判断を保全し、元の内容に戻して原本再照合、再保存の順で進みます。
原本の差替えを意図している場合は新規解析からやり直します。書き出し前は未選択分も含めて照合します。

### 既存のPR4出力から始める

```powershell
$run = '実行した runs/<実行ID> の絶対パス'
$root = Join-Path $run 'captures'
$report = Join-Path $run 'report/proposals.json'
$cal = 'PR4で使った校正JSONの絶対パス'
# 以前の登録やPR4 reportの中に作らず、別の新規directoryにする
$work = Join-Path $env:USERPROFILE ("sdvx-review-" + [guid]::NewGuid().ToString())
$common = @($root,$report,$work,'--calibration',$cal)
# PR4で指定した場合に限り、完全に同じ addon / 表示条件を指定
# $common += @('--addon','既存addon.jsonの絶対パス','--condition','jp')
Invoke-ReviewPython -m tools.select_review @common
# 再開
Invoke-ReviewPython -m tools.select_review @common --resume
```

初期一覧は保留・無効と右欄要目視の和集合（重複なし）。通常候補も見るには
「要確認のみ」のチェックを外す。曲・キーの検索、直接/推定、未登録、
右欄未照合、競合、例外、訂正済み、未処理、近似などで絞り込める。
長い曲名・同名曲は曲キーとアーティストで区別する。第4枠は一律MXMと表示しない。

- 左の曲グループ→中央の4枠と撮影一覧→右でジャケット・左右曲名・
  アーティスト・レベル・右欄バッジ・候補/次点・根拠を比較。
  4枠は現在の割り当てと実在譜面を基準に「撮影済み・絞り込み対象外」、
  「未撮影」「譜面なし」「枠未確定」を区別する。非表示の撮影は選択・承認できない。
- 画像ボタンで原寸、推定元の撮影を別表示。Ctrl+N で次の未処理、
  Ctrl+Left/Right で表示中の撮影、Ctrl+S で保存。
- 曲・枠の訂正は該当行だけを保留にする。別グループに移したり個別に
  却下・再撮影・追加見本(example)を選んだりできる。同じ譜面の
  代表は1撮影のみ。追加見本は通常承認数を増やさない。
- 「複数曲一覧・候補取込」で条件内の全撮影を選択できます。画面外も含みます。
  Shiftで範囲を選んで「選択範囲を追加」、選択列で曲、ジャケット欄で枠を切り替えます。
  検索やフィルターを変えるとチェックを解除します。Spaceで自動スクロールを停止・再開します。
  通過だけでは承認されません。ダブルクリックで詳細に移り、一覧を開き直すと元の位置に戻ります。
  「途中保存」で位置と台帳を保存します。確認画面の対象・除外理由・変更差分を確認してください。
  取消は現在のセッションの直前の一括分だけです。対象を個別変更した場合は取消を拒否します。
- 推定の一括には、その撮影に対応する別枠の直接根拠が2件以上、同時または既に承認されている必要があります。
  例外は当初から直接根拠が1枠だけで、同枠全体首位（旧距離9以下・別曲差4以上）、
  3領域それぞれ0.999以上、実機全枠に重複・競合・保留のない同曲の提案が揃う場合です。
  根拠が承認済みか今回承認されることが必須です。推定は直接提案に変えません。
  詳細のチェックによる一括は従来どおり表示グループ内です。
- 協力者のJPEG切出し専用の [schema 2 と流用台帳](select_contributor.md) は別経路です。通常撮影の要件は変更しません。
- 「候補表を読む」はローカルJSON（schema 1、origin_master_sha256、rows）を事前検証します。
  各行に source、digest、meta_sha256、song（DBキー）、slot、levels、all_no、individual が必要です。
  番号・順序を照合には使いません。調査元と現在のマスタの差、無効・競合を確認してから反映します。
  新規・個別確認は未承認のまま保存し、一致済みの提案を保持します。通常候補だけ「手動案」で別に一括承認できます。
  候補表も同じ場所に保持し、変更しないでください。変更時は新規作業で再確認します。
- 曲名の異なる譜面は詳細の「実機表示名」で撮影別に記録します。共通・無効絵は通常承認せず、
  画像と譜面が確認できたものだけ追加見本にして[例外定義](select_register.md)を別途作ります。
  原本フォルダーを変更せず保管し、私用 export.json の observations と title_regions から
  左右曲名・アーティスト領域、画像指紋、対応先、例外と別名を追跡します。共有対象は検証済み addon のみです。
- 右欄未照合、保留、競合、根拠喪失、重複は一括承認から除外。
  目視で独立に確かめたものだけ個別承認を試せる。
  無効、切替中、信頼できる難易度/レベル矛盾、既知例外、異曲同一/
  近似画像の未解決競合は個別承認でも阻止。PR4の強い矛盾について
  機械的に解消できない場合は保留・再撮影・例外経路とする。
  未知の共通画像・No Image・スクロール・一時的な画面変化を自動的に
  完全識別する機能はないので、通常画像であることの確認が不可欠。
- 直接根拠を保留・訂正・却下した場合、その曲の推定行を再確認へ。
  既承認の推定も未確定へ戻る。個別確認が必要な直接根拠の判断が
  保存から欠落した場合、一括承認の再開・保存・書き出しは拒否する。
  人の訂正を他枠へ伝播しない。
  画像のハッシュは各撮影自身のもの。

### 保存・書き出し・登録は別々

review_state.json は非公開の作業履歴。保存時の排他・版照合・原子的置換により、
二重起動・書込み失敗から既存の正常な状態を保護する。別プロセスが更新したら
再開して判断を見直す。撮影、PR4出力、校正、マスタ、addon、設定の同一性は
外部起動・再開でPR4を再計算し、書き出しでは原本全体と確定直前の判断・版を照合する。元画像を変更した場合は
古い判断を持ち越さず、新しいPR4出力を作り直す。全撮影のPNG digestとmeta SHAを
別々に確認。GUIは承認時に表示する画像自体も照合する。

```powershell
$export = Join-Path $env:USERPROFILE ("sdvx-register-" + [guid]::NewGuid().ToString())
Invoke-ReviewPython -m tools.select_review @common --resume --export $export
Get-Content "$export/decisions.json" -Encoding UTF8
```

この操作は新規の隔離出力先にPR1仕様の decisions.json を明示的に書き出すだけ。
キー未定・再撮影依頼は作業側に残り、承認済み通常画像のみ stable_normal:true。
既存addonや承認履歴は変更しない。登録が必要なときだけ、原本・設定が
変更されていないことを再確認し、出力ディレクトリをPR1の新規作業先として
[既存の登録手順](select_register.md)を明示実行する。

```powershell
# 本物の画像を登録する場合のみ。デモでは実行しない。
Invoke-ReviewPython -m tools.select_register $root $export
# 既存addonをPR4の入力に指定していた場合は同じファイルを統合入力として渡す。
# Invoke-ReviewPython -m tools.select_register $root $export '同じ既存addon.json'
```

例外は従来の exceptions.json 経路で別管理。過去の承認は決定行を消しても撤回されない。
訂正や撤回時は旧作業先を保管し、新規先で再構築する。
リンク/ジャンクションを含む撮影ツリーはPR1への書き出しを停止する。
原本を消さず、別の正常な撮影先で仮提案を再生成する。
出力後に原本が変更された場合は必ず再検証・再出力する（PR1のdigestはmetaを含まない）。
作業・原本・登録先を外部から同時編集しない。OS排他は同ツールの保存・出力を直列化するが、
外部プログラムによる任意のファイル差替えを完全に防ぐことはできない。
大量撮影のPR4再計算は分単位になる可能性がある。画面の表示中は現在選択中の比較画像だけを読む。

### 台帳・不足一覧・分担

GUI「難易度別台帳」で撮影、仮提案、目視確認、書き出し、登録を区別し、
枠、レベル、曲、理由で絞る。未割当の撮影は別リスト。
全実在譜面が分母。旧8×8なし・別ジャケットのNOV/ADV/EXHを抽出できる。
未撮影の兄弟枠を補完しない。既存addon未指定かつPR1検証なしは登録未集計。
登録済み通常＋検出/保留が個別に検証された例外＋未対応＝実在譜面数。
例外グループの所属だけでは対応済みにしない。

GUIで当該回の export.json とPR1作業先を指定すると、入力・承認一覧・addon・
統合結果・不足一覧・承認履歴・未完了トランザクションを照合。古い/失敗した結果は拒否。
PR4で無効になった画像は、診断用ハッシュの有無に関係なく、PR1と同じ
読み取り専用の単一撮影判定でハッシュ・除外理由・曲名画像の欠落を照合する。
ジャケット欠落・破損は切替中判定より先に発生し、右曲名だけ欠落した通常画像は
PR1でハッシュを持つことがある。現在の入力に対応した正しい結果だけを受理し、
無効画像は通常承認や例外の根拠にしない。古い除外結果による分担出力を拒否する。
除外エラーの文言はOSや元画像パスに依存しうるため、同じ環境・入力で照合する。
相対パスで実行してもPR1とPR5は撮影元を同じ絶対パス表記にそろえる。
修正前に相対パスで生成した登録結果がエラー文言の差で拒否された場合は、
旧作業先を保管し、既存の目視判断から新規の隔離先に書き出して再登録する。
以下は入力・判断・既存addonが変わっていない場合の再生成手順。
旧登録結果を手編集したり上書きしたりしない。

```powershell
$absoluteRoot = (Resolve-Path -LiteralPath $root).Path
$retryExport = Join-Path $env:USERPROFILE ("sdvx-register-" + [guid]::NewGuid().ToString())
Invoke-ReviewPython -m tools.select_review @common --resume --export $retryExport
# PR4の入力に既存addonを指定していた場合は次の登録コマンドに同じaddonのパスを追加する。
# 例外を使う場合は確認済みの例外定義も新規先で再確認してから登録する。
Invoke-ReviewPython -m tools.select_register $absoluteRoot $retryExport
```

新規先の export.json とPR1作業先を指定して台帳を照合する。
登録結果の照合は今回の明示出力と同じ既存addonを使った隔離作業先が対象。
GUIまたは次のCLIで私用台帳を別先へ書き出せる。

```powershell
$ledger = Join-Path $env:TEMP ("sdvx-ledger-" + [guid]::NewGuid().ToString())
Invoke-ReviewPython -m tools.select_review @common --resume --export-manifest "$export/export.json" --registration $export --ledger-out $ledger
Get-Content "$ledger/ledger.json" -Encoding UTF8 | Select-Object -First 30
# 実際の missing.json から必要キーだけを1行ずつ keys.txt に保存。
$keys = '担当者に割り当てるキーのテキストファイル'
$share = Join-Path $env:TEMP ("sdvx-assignment-" + [guid]::NewGuid().ToString())
Invoke-ReviewPython -m tools.select_review @common --resume --export-manifest "$export/export.json" --registration $export --assign $keys --assignment-out $share
# 同じ keys.txt は PR1 の --assign にも利用可能
Invoke-ReviewPython -m tools.select_register $root $export --assign "$share/keys.txt"
```

未対応かつ当該回missing.jsonに含まれるキーだけ選択可能。登録後に再度PR1を
実行する場合は指定済み外部addonも維持する。協力者に渡すのはassignment.json
（公開マスタの曲/譜面キー・タイトル・枠・レベル等）だけ。画像・個人名・
私用メモ・パス・履歴・校正・review_state.json・export.json・ledger.jsonは
共有しない。合成マスタでは協力者用書き出し不可。

## 開発検証

```powershell
Invoke-ReviewPython -m unittest tests.test_select_review tests.test_select_review_inputs tests.test_select_review_ledger tests.test_select_review_ui
Invoke-ReviewPython -m unittest discover -s tests
Invoke-ReviewPython -m tools.benchmark_select_review
```

ベンチマークは8,629件の合成検証済み行で、画像読み込み・PR4再計算・Qt起動を
含まない。重複主体と異なる入力を区別する。実画像の精度、WindowsのGUI、
実際の運用でのHDD等の負荷は別に確認する。

## 撮影のみ・要手動紐付け（PR #75）

明示的な単発撮影で保存した `capture-only/capture_*` は通常の `chart_*` と別扱いです。
`ReviewNew` は普通の撮影と同じ固定集合の仕組みで、専用の5画像と必須の
撮影証拠 (`capture.json`) をそのまま凍結し、同じ集合だけを再開します。
欠落・変更・未知の形式や配置は通常候補へ昇格しません。旧版ではこの素材を
取り込めません。名前の変更・旧形式への変換で回避しないでください。

- 絞り込み「撮影のみ（全件）」または「撮影のみ・未紐付け」で残数を確認。
- 前後の撮影は専用ボタンで撮影順に選択。通常の次の未処理操作も使用できます。
- 5原寸画像・文字断片・撮影理由・取得証拠、候補の距離/次点差・観測レベル、
  選択した曲の承認済み枠/未確定枠/譜面なしを比較します。
- 候補がない場合もマスタ検索から実在譜面を指定できます。
  検索ではHTML参照の表示文字と原文の両方を扱いますが、曲・譜面キーは原文のまま。
- 「個別の通常承認」で画像・実在枠・数字・警告を確認し、紐付け根拠を記入した
  場合だけ、その撮影自身のハッシュを使う個別承認になります。
  文字不足を理由に一括承認・他枠の推定元へ変更することはありません。
- 保留・却下・再撮影は通常承認ではありません。未確定素材は譜面台帳の撮影済み
  欄や登録用出力に入りません。手動待ち・再撮影・無効等を別集計します。
- 書き出し時は証拠を再取得するため、原本変更や古い承認では停止します。
  以降の明示登録は従来通り別操作で、旧出力を上書きしません。

開発用の合成 session/ledger/登録連携の回帰:
`Invoke-ReviewPython -m unittest tests.test_select_review_capture_only`。
Windows実機・実GUI操作の確認とは別扱いです。

## 追加見本と一覧再開の確認（PowerShell 5.1 / Windows版 uv.exe）

上の `Invoke-ReviewPython` を定義して、テストだけを先に実行できます。

```powershell
Invoke-ReviewPython -m unittest -v tests.test_select_review_examples tests.test_select_overview_position
```

1. 合成デモの未提案行（例: chart_C_adv）で「追加見本…」を押し、曲・枠の指定案内だけ出ることを確認。
   旧下書きで未紐付けの見本があれば、作業先をバックアップし、再開時に案内された撮影IDを検索します。
   未訂正のまま書き出すことはできません。
2. 「曲・枠を訂正」で曲と実測枠を選び、いったん保留。別名がある場合は「実機表示名」で記録。
   「追加見本…」のキャンセルでは判断を維持し、再度開いて区分と個別の根拠を記入します。
   見本登録後の別名変更は保留に戻るので再確認します。
3. 「複数曲一覧・候補取込」で絞り込みと検索を併用し、途中保存。詳細との往復や再開後も
   条件と上端の撮影を確認します。以前の選択を新たに承認する操作ではありません。
   検索条件と位置はローカル下書きだけに記録します。
4. 保存・終了・再開・新規先へ書き出し。見本の撮影ID、譜面キー、画像digest、根拠、別名を
   判断JSONと export.json で突き合わせます。デモ出力はここで終了し、登録には使いません。
5. 本人が実画像を確認した場合のみ[隔離登録](select_register.md)へ進みます。
   通常の追加見本と、例外定義の approved_sources に明示するものを区別します。
   共通絵は図柄単位で所属曲を確認し、無効絵を曲の判定根拠には使いません。
