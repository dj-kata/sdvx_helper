# 選曲ジャケット収集と確認を支援する（PR 6）

Windows版SDVXの選曲画面専用。実機校正を指定し、起動時点から処理と待機理由を
コンソールに表示する。アプリ本体、Portal、実登録、アップデーター、認識モードには触れない。
撮影は未割当・未承認の素材を作るだけ。8×8/16×16の一致は省略条件にしない。

## Windows PowerShell

リポジトリ直下で実行。既存の .env の WUV（Windows版uv）を使用し、一時隔離環境で
固定依存を準備する。既存 .venv は変更しない。校正JSONと参照PNGはPR4で使用した
ローカルセットを指定する（自動ダウンロード、Portalへの接続なし）。

```powershell
$cal = 'C:\path\to\calibration.json'
# 旧試験版の collection-XX を使う場合も -Out で明示できる
$root = Join-Path $env:LOCALAPPDATA 'sdvx-select-collection\collection-01'
# 人工2曲のみの模擬実行。実キー送信・Spout・実画像なし
.\tools\Collect-Select.ps1 -Mode All -Count 3 -Simulate
# 手動：OBS Spout sender（既定 Spout_OBS_Filter）を設定、曲を選んで約1秒以上保持
.\tools\Collect-Select.ps1 -Mode Manual -Calibration $cal -Out $root -Once
# 追加見本を1件（既存と完全一致しても保持）
.\tools\Collect-Select.ps1 -Mode Manual -Calibration $cal -Out $root -ForceOnce
# 任意の局所領域/回転が必要な場合は -Region X,Y,W,H -Rotate 90 -FlipY
```

Manualは既定で連続待機、F9またはCtrl+Cで停止。指定画像からの明示的単発確認は
`-InputFile 'C:\path\to\screenshot.png' -Once`、手動デスクトップ代替は
`-Screen -Region X,Y,W,H`。保存画像入力はライブ3フレームの安定証明ではなく、
未検証の静止素材としてメタに記録する。フォルダ・暗転・認識不能は保存しない。
画像入力、手動、ReviewNew、模擬はキーボード送信器を生成しない。

### 第4枠の校正候補をローカルで比較する

従来の7枚（K7）を基準として残す。校正の自動切替はない。既存の
`-Calibration` / `--calibration` に明示したJSONだけが対象となる。
[私用校正の形式](select_propose.md)に従い、原本を退避し、PNGを含む作業用コピーで
候補ごとに別名のJSONを作る。`digits` は同一のまま、`right` の配列に
`{"image":"example/difficulty.png","slot":"APPEND","level":19}` のように
目視確認した84×72の原寸PNGを追記する。パスはJSON配下の相対パスのみ。
同じ枠・レベルの既存行は置き換えない。校正元と評価用の画像は分離する。

|候補|追加する第4枠の表示とレベル|APPENDの見本数（17 / 18 / 19）|
|---|---|---|
|K7|基準のMXM 17、GRV 18|1 / 1 / 0|
|K8|K7にVVD 18|1 / 2 / 0|
|K10|K8にINF 18、HVN 17|2 / 3 / 0|
|K11|K10にXCD 19|2 / 3 / 1|

K11の右数字見本は06・13・15・16・17・18・19。表示6種の目視内訳と
数字の網羅範囲は別。表示種別を譜面キーにせず、認識値は共通の `APPEND`。
左の選択タブとその位置の数字を期待値とし、非選択の第4枠の存在から補完しない。
右枠と右数字は独立に照合する。`covered` はそのラベルに有効な見本があることを示し、
字形の網羅や今回の読取成功は保証しない。受動比較の `method_e.frames` で
`badge_coverage` と `badge_components.slot` / `.level` の判定・理由・最良候補・
次点差を確認する。未確定時の最良候補は読取値ではない。右一致でも画質保留は残る。

#### 右の数字見本をLv01～20まで増やす（任意・オフライン）

Kの数は右バッジの枚数。左は数字を1桁ずつ読み、右は難易度名と2桁の数字を
別々に照合する。左で02を読めても右に02の見本がなければ、左の値で補わない。
K11の全見本を残し、次の順で別の校正JSONを作る。左の `digits` はK7のまま。

- K19はK11に12・14・04・05・01・03・09・10を各1枚追加。
- K24はK19にNOV 02・ADV 07・ADV 08・EXH 11・APPEND 20を各1枚追加。

評価画像は右バッジの原寸84×72のRGBが見本のいずれかと一致したら除外する。
32枚での右一致はK7・K11・K19・K24の順に5・9・17・32枚。固定K24の
見本5枚を除いた27枚は全件一致し、追加レベルの別画像10枚も含む。
07はADVからNOV、08はADVからNOVとEXH、11はEXHからADVでも照合できた。
Lv01～20の数字が揃っても、枠とレベルの全組合せを検証したわけではない。

#### 候補を検査して切り替える

以下はリポジトリ直下で既存のWindows版uvを使うオフライン読込検査。
候補ごとに実行し、枚数・内訳と目視ラベルを照合する。同一画素の二重登録や
相反するラベル、見本の文字不足があれば候補を使わない。

```powershell
$uvLines = @(Get-Content -LiteralPath .env | Where-Object { $_ -match '^WUV=' })
if ($uvLines.Count -ne 1) { throw 'Check WUV' }
$WUV = ($uvLines[0] -split '=',2)[1].Trim().Trim('"').Trim("'")
if (-not (Test-Path -LiteralPath $WUV -PathType Leaf)) { throw 'Check Windows uv' }
$k7 = Read-Host '基準K7のJSONの絶対パス'
$candidate = Read-Host '検査する候補JSONの絶対パス'
@'
from pathlib import Path
import sys
from tools.select_collection_capture import load_calibration
base, candidate = [load_calibration(Path(p)) for p in sys.argv[1:]]
def rows(cal):
    return [t for t in cal["identity"]["templates"] if t.get("right")]
def digits(cal):
    return [t for t in cal["identity"]["templates"] if "digit" in t]
refs = rows(candidate)
if len(rows(base)) != 7 or not base["identity"]["complete_digits"] or digits(base) != digits(candidate):
    raise SystemExit("check K7 and digit templates")
def label(t):
    return t["slot"], t["level"], t["pixels_sha256"]
if not set(map(label, rows(base))).issubset(map(label, refs)):
    raise SystemExit("missing K7 references")
if len({t["pixels_sha256"] for t in refs}) != len(refs):
    raise SystemExit("duplicate or conflicting badge")
if not all(t["valid_slot"] and t["valid_level"] for t in refs):
    raise SystemExit("invalid badge ink")
print(len(refs), {k: len(v) for k, v in candidate["right"].items()})
'@ | & $WUV run --isolated --locked --python 3.12 python -B -X utf8 - $k7 $candidate
if ($LASTEXITCODE -ne 0) { throw 'Check calibration' }
$cal = $k7
```

読込検査後、同じ静止画のオフライン比較時だけ `$cal = $candidate` として
`-Calibration $cal`（Pythonは `--calibration`）で明示する。K7に戻すときは `$cal = $k7`
として新規出力先を使う。既存の収集・承認データと混在させない。

### 自動送り (Down / All)

> 現在は通常巡回を保留。下記「1操作の観測」を先に参照。

**実ゲーム操作は明示的に自動モードを指定し、READY後に sv6c.exe を前面で
F8を押して離して初めて開始する。** 起動中・再接続だけでは送りを開始しない。
他のソフトに触れると停止。F9を押すかCtrl+Cで停止。キー設定が下記と一致するか確認し、
十分に様子を見ながら少数曲から試す。長時間無人実行や完全網羅を前提としない。

```powershell
.\tools\Collect-Select.ps1 -Mode Down -Count 2 -Calibration $cal -Out $root
# NOVで開始、難易度上げ=右、下げ=左（逆配置の場合 -Reverse）
.\tools\Collect-Select.ps1 -Mode All -Count 2 -Calibration $cal -Out $root
# 別セッションなら -Session 2（-Out 未指定時）
.\tools\Collect-Select.ps1 -Mode ReviewNew -Calibration $cal -Out $root
```

Countは開始曲込み。Down=1は↓0回。AllではNOV・ADV・EXH・確実に存在する第4枠を
実際に見て保存し、戻りでは再保存しない。最終指定曲は最上位枠で停止。4枠→3枠曲の
Count=2の操作例は→→→、←←←、↓、→→。全曲ビュー・楽曲パックとも次の曲がフォルダなら
Count未到達で最後の曲のNOVまで戻り↓を1回だけ送る。その後、同じ選曲UIの外枠、
4枠の数字の明確な空欄、タブに選択強調がないこと、右欄レベル・難易度の字形がないこと、
左欄空白、右選択行の文字を新しい3フレーム以上かつ0.6秒以上照合してから境界停止。
空欄候補にはPR4の数字判定で明確なblankが必要。その上で暗いパネルの滑らかな濃淡、
角の縁、左右対称で反復する小さな装飾、タブ端の幾何学的な段差、右欄の幅のある背景境界を
確認する。中央の丸い装飾は左右だけでなく上下の丸み・濃淡と周囲の装飾との強度を
照合する。右バッジは単独の色ピークだけで空欄を決めず、幅のある面と境界の
背景再構成がピークを説明できる場合のみ許容する。新たな局所的字形・部分欠け、
形状の根拠がないパネルは空欄にしない。
特定の撮影画像・色・ハッシュを空欄テンプレートとして内蔵せず、校正やPR4閾値は変更しない。
マスタ上の第4枠の有無は画面上の枠数を置き換えない。フォルダは保存・曲数に含めず、
到達後にキー送信しない。起動時からフォルダなら開始できない。Count到達時は境界確認の
↓も送らない。暗い直下行だけで境界扱いしない。一時欠落は保留、不明表示・ロック等で
証拠が得られなければタイムアウトまたは異常停止。

送信は↓・←・→のみ、押下/解放を対にする。前景HWND/PID/実行ファイルを確認。
保存成功または実ファイル再照合による重複（完全一致／厳格な再撮影一致）後、
さらに新しい画面で同一選択を確認する。
Spout最新サンプルの世代・連番・単調時刻に加え、送信元の新規通知を確認する。
再取得だけではREADY・安定・保存後確認・送信直前確認・境界停止を進めない。
同じ画素でも送信元の新規通知があれば新しい取得として扱う。
送信前の最新画面の再確認・鮮度・フォーカスに失敗した場合は追加入力せず停止。
OSのSendInputはグローバルであり、別アプリのフォーカス奪取との完全な原子性はない。
送信元の新規通知を確認できない場合は理由を表示し、待機または安全停止する。
Manualは従来どおりフォールバックでも手動撮影可能（自動入力には使用しない）。
新規通知は送信元の状態を連続監視する保証ではなく、確認済みサンプルの新規性の証拠。
無変化・入力途絶・解像度変更・再接続で勝手に再開しない。画面の同一性が不明なら停止し、
読み取り不能の第4枠も「なし」とは扱わない。曲送りは左曲名と右曲名の独立した変化の根拠を
必要とする。右端に独立した小さい囲み表示が確認できる場合は収集用文字判定からのみ除外。
右端が欠けた緑の状態表示は、本文との空白、文字の高さ・分布、局所的な暗い背景の境界が
独立して確認できる場合に限って除外する。根拠が不足する緑文字は残す。
文字が端に近いこと／実際に移動した証拠を区別し、スクロールの判別が曖昧な場合は停止する。
保存PNGやPR4の特徴量、再撮影重複の照合条件は変更しない。

特定の楽曲でEXHと第4枠の表示が別になり、通常の同一曲確認が成立しないときは、
[表示差のローカル承認](select_collection_variants.md) を明示したAllモードのみで横移動を
許可できる。既定・Down・Manual・PR4/PR5には例外を適用しない。戻りは実際の訪問枠を
再照合し、未観測の枠は補完しない。

合成画面での枠や文字の確証条件は実機の全UIパターンを保証しない。直下行の確実な
識別特徴を取得できない場合、隣接性未照合と記録するので1曲飛ばしの完全検出はできない。
ロック・未所持が通常画面と同じ証拠を示す場合の専用識別、微妙な暗転やスクロール、
異なるスキン・機種なども実機で要確認。全曲完了と宣言せず、台帳で未取得を確認する。

### Windows で最初の保存前後を測定する（矢印送信なし）

まず旧校正と通常の Spout 送信元で、前回止まった長い曲を1曲だけ確認する。
下記は同じ認識・重複検索・PNG 保存・読み戻し検証・進捗更新を実行する。
30秒の固定位置診断とは異なり、**実際に1枠を新規の隔離先へ保存**する。
F8 で開始し、F9 で終了できる。矢印の要求を作る前に停止するため、ゲームへのキー送信はない。
実機でわざと飛び越しやフォーカス喪失を起こす必要はない。

Windows PowerShell で上記の `$cal` を設定し、次の関数を読み込む。
`.env` の WUV は Windows で実行可能なパスを使用する。
各試行の前にゲームで指定の枠を選び、起動後はゲームを前景にして F8 を1回押して離す。
F8 が受理されなければ F9 で終了し、診断を確認する。

```powershell
function Invoke-SelectStartDiagnostic {
    param([ValidateSet('Down','All')][string]$Mode = 'Down')
    $out = Join-Path $env:LOCALAPPDATA ("sdvx-start-" + [guid]::NewGuid())
    $previous = $env:SDVX_COLLECTION_VARIANTS
    try {
        Remove-Item Env:SDVX_COLLECTION_VARIANTS -ErrorAction SilentlyContinue
        .\tools\Collect-Select.ps1 -Mode $Mode -Count 2 -Calibration $cal -Out $out -DiagnoseStart
    }
    finally {
        $env:SDVX_COLLECTION_VARIANTS = $previous
        $zip = Join-Path $out 'start-trace.zip'
        if (Test-Path -LiteralPath $zip) { Write-Host "Diagnostic ZIP $zip" }
    }
}
```

1. 第4枠で `Invoke-SelectStartDiagnostic -Mode Down` を実行する。
2. 終了後、同じ曲の NOV に手動で戻し、`Invoke-SelectStartDiagnostic -Mode All` を実行する。

両方とも、1件保存・矢印0回で `diagnostic_before_input` になれば開始診断は成功。
どちらかが停止した場合は実入力へ進まず、該当する試行の ZIP を手元で確認する。
それより前の安全停止では終了コード1でも ZIP を確認する。診断は終了時に
`[START_TRACE]` と同じ内容を1試行1個の `start-trace.zip` に直接書く。
コンソールの抽出フィルターは不要。共有する場合はこの ZIP だけにする。
撮影フォルダ、校正、承認ファイル、コンソール全文は含めない。

- スクロール追跡中、次の操作が残り認識・照合に時間がかかった場合は、各枠の保存・重複確認の前後でも映像を取得する。
  `save_checkpoint` は取得順で照合する中間映像。保存に使う5枚は元の同一フレームから切り出す。
  保存直前の映像が取得から時間を経て届いた場合や、保存対象のレベル欄・難易度表示が参照画像から変化した場合は、
  保存と並行して専用スレッドでその1件を照合する。保存が先に終わったときは、並行照合の完了後に
  保存直後の中間映像を照合し、先読みを追加せずに次の映像を取得する。
  Spoutの取得、画面操作、保存は元のスレッドで行い、保存確定と照合完了の両方を待つ。
  `age_ms` は取得から受信処理の完了まで、`processing_age_ms` は取得から照合開始まで、
  `queue_wait_ms` は受信処理の完了から照合開始までの時間。いずれもミリ秒単位。
  `stale_frame` は照合開始時の鮮度不足、`sender_unconfirmed` は送信元の新規発行未確認を示す。
  照合が長引く場合は次の照合前に映像を取得し、未確認の映像は処理中を含めて最大2件に保つ。
  先読みが続いた場合、最後の中間映像では同じ画面配置でレベル欄と難易度表示が参照画像と完全一致するときだけ、
  その2領域の読取結果を再利用する。曲名・アーティスト・ジャケット・隣接行は新しい映像で確認する。
  先読みをここで終え、送信直前の2回の確認は通常の取得周期に戻す。処理が追い付かず取得間隔が350msを超えた場合は停止する。
  中間映像からは入力せず、保存後に発行された新しい映像で再確認する。
  `reason_code=acquisition_gap` は追跡の取得間隔超過、`digit_changed` は桁画像差。
  桁比較で止まり追跡が未評価なら `tracking` は `not evaluated` のままになる。
- F8 不受理時は直近4回までの `F8 rejected` 行を見る。終了行の `F9` は利用者による停止。
  `reason_code` は枠変更が `slot_changed`、読取値変更が `levels_changed`、桁画像差が
  `digit_changed`、前面確認の拒否が `focus_rejected`、新規映像未確認が `sender_unconfirmed`。
  候補を比較した場合は `previous_slot` と `slot`（NOV から順に 0〜3）、取得間隔 `interval_ms`
  を記録する。比較していない場合の間隔は null。
  同じ映像を再取得したときの拒否は `source=cached`。再取得時刻は `times` に残し、
  同一世代・連番・取得時刻の根拠が連続している場合だけ、元の枠と取得間隔を
  `comparison` に記録する。根拠が途切れた場合は `cached_unverified` として過去の桁差を使わない。
  `digit_failures` は差のある枠と桁
  （`tens` は十の位、`ones` は一の位）。桁の情報がない場合は null、桁差の報告がない画像比較は空配列。
- `trial` は起動内の識別子、`generation` は送信元名を含まない世代の通し番号。
  `sequence` と `acquired` は受信側の連番と取得時刻。連番の飛びだけでゲーム側の欠落数は分からない。
- `times` は単調時計の秒。各 `_start` と `_end` の差で認識、重複検索、PNG 書き込み、
  検証、進捗更新、保存全体、待機、次の取得を分ける。`age_ms` は取得から処理開始まで、
  `interval_ms` は直前の有効観測からの取得間隔。未実行の処理には時刻がない。
- `vs_f8` と `vs_previous` は終了後の比較。`measured_dx` は左曲名・アーティスト・右曲名の順で、
  一意に測れない変位は null。実際の追跡は `tracking` と `panes` に分けて記録し、
  `not evaluated` は未評価、`acquisition gap` は350ms超過。停止後に計算した変位は入力根拠に使わない。
- 30秒診断の `digits_exact` は正規化配列の完全一致、
  `collection_digit_failures` は収集用の桁別照合の失敗一覧。選択中の数字の弱い輪郭変化や、
  字形と位置を保ったまま枠の縁に沿って連続する陰影の変化は許容する場合がある。
  正規化で陰影の一部が消えたときは、選択枠の2桁の両端に同方向の明暗差があるかを
  元のRGBで補足する。二値判定が変わった画素には周囲の明暗変化と安定した線・背景の両方を求める。
  強い発光では数字の外側にある上辺の色変化と両端の光の向き・強さ・広がりも照合する。
  各桁の線と背景、位置が保たれていることを別に確かめる。起点は F8 のまま更新しない。
  読取値・他の枠・選択位置の確認は別に行う。

診断で保存後の処理時間と追跡継続を確認する。実入力の試験に自動で進まない。

### 1操作の観測（通常巡回は保留）

↓1回で2行進む原因の切り分け中は、通常の Down / All を再開しない。
保持要求は DOWN・LEFT・RIGHT すべて12ms。Windows単発試験でDOWN 20/20、左右各5/5が1段移動
（自動巡回の成功率とは別）。手動の短い押下でも2行進む報告があり、
単独送信での成功だけでは自動収集での解消を判断できない。
`requested_hold_ms` と `hold_ms`（押下受理から解放受理までを
`time.perf_counter_ns()` で測った `hold_ns` のミリ秒換算）を区別する。
受理を確認できない場合は実測値を null とする。
同じ Windows セッションの本ツールの Down / All は出力先を変えても同時実行できない。
別の入力ソフトやデバイス、ゲーム内の入力解釈、画面反映の違いは区別できないので、
他の入力源の有無と目視した移動を試行ごとに手元で記録する。

比較する場合は、まず **自動送信0回** の受動観測だけを使う。上記の `$cal` を設定し、
ゲームと端末を同時に見られる状態で READY 後にゲームを前面にして F8 を押して離す。
移動元の1枠保存後、`[PASSIVE]` が出たら画面を見ながら早めに手動で↓を1回だけ押す。5秒で観測終了。
F9 やフォーカス喪失、矛盾・飛びの検出で停止。ほかのキーや手動の押下時刻は記録しない。
移動先を保存しない。移動元の文字が流れて比較不能になっても、元行の比較不能だけでは
移動後の矛盾としない。独立した行・絵の移動の根拠を観測するまで未確認とする。
`[PASSIVE_RESULT]` の `outcome` は移動確認ありで完了した
`completed_move_confirmed`、移動を確認できず完了した `completed_unconfirmed`、中断した
`interrupted` を区別する。終了コード0や `passive_observation_complete` だけでは
移動確認とみなさない。目視でも移動を確認し、観測と目視が一致しない場合や移動未確認の場合は
自動試験に進まず再試験を待つ。受動観測結果は自動送信の許可に使用しない。
`source.at` は観測開始前の最終照合映像、`started_at`・`ended_at` は観測開始・終了、
`first_new`・`last_new` は窓内の初回・最終新規映像。状態別 `status_counts` と
`new_publications` は同じ映像を重複計上しない。`max_gap_ms` は連続する新規映像間の最大間隔
（2件未満ならnull）。`first_new_wait_ms` は観測開始から初回新規映像までを示す。
移動候補・飛び・矛盾の有無も併記する。

```powershell
$out = Join-Path $env:LOCALAPPDATA ("sdvx-passive-" + [guid]::NewGuid())
.\tools\Collect-Select.ps1 -Mode Down -Count 2 -Calibration $cal -Out $out -ObserveDown |
    Tee-Object -FilePath "$out.log"
```

**自動入力を伴う比較は任意**。実施を判断した場合だけ、別の新規出力先で
`-ObserveDown` を `-DiagnoseOne` に置き換える。F8 で明示開始後、Down なら↓、
All なら NOV から ADV 方向の矢印を最大1回送る。正当な移動先を確認できれば保存して終了。
再送・逆補正・自動再開なし。飛びの疑い・確定はどちらも移動元の保存だけを残して停止する。
各診断は併用不可。ログ・画像・パスは公開しない。手元での抽出例は以下。

```powershell
Get-Content -LiteralPath "$out.log" | Select-String '^\[(MOVE|OP|ROW|START_EVIDENCE|START_TRACE|PASSIVE_RESULT)\]'
```

- `[OP]` と `[MOVE]` は `run_id` と `id` で対応する。受動観測は `id=null` で OP なし。
  `at` は共通の単調時計（秒）、`ms` は移動元の最終照合フレームからの差。
  API 受理・解放とゲーム内の移動回数は別に扱う。
- `source` は送信直前まで保持できた行を示す。`frame.rows` の `selected`・`expected`・
  `two_below` は移動元・直下・2行下と現在の選択行の比較。`above`・`skip_above` は
  元行・直下と現在の上行の比較。異なるフレームの部分一致を合成しない。
  `skip_frame` の対は停止の根拠に限定し、入力の許可には使わない。
- 横移動では `above`・`below` が上下同位置の比較。文字と絵を個別に確認する。
  読取不能時の処理時間を次の取得までの待ち時間に算入する。鮮度350ms、移動直後の照合400msは維持。
  `first_valid` は目的枠・レベルが読めた最初の時刻で、同一曲の確定とは別。
  `pin` が候補固定、`settled_at` が安定判定時の取得時刻。`comparison` は直接・追跡・
  移動直後の照合結果（未評価は null）。NOV→ADV は表示差承認の対象外。
  到着時に文字が静止した場合も、送信前の3欄と新しい候補IDを結び付け、
  非文字領域・レベル・隣接行・3欄の原位置がすべて連続して一致するときだけ
  `stationary_bridge` を成立させる。候補固定後の欠落や位置変化は保持し、
  `stationary_frames` と `stationary_failure` で確認する。保存後も再照合する。
- 拒否時の `changes` は候補固定時との領域別の変更画素数、最大階調差、各切出し内の
  外接矩形（右・下端を含まない）。`center` はジャケット中央の比較範囲が基準。
  差の原因は別途確認し、候補の差し替えや許容値の拡大はしない。

### 上の行が一時的に欠ける場合と Windows での比較

↓送信直前まで確認した2行下と直下が、送信完了後の同じ新規フレームで
選択行とその上にそれぞれ一致したら、後で上の行が見えなくなっても移動先を保存しない。
`[ROW]` の `skip_frame` と `[OP]` の同じ↓の `transition`（`id`、`row_detail`）を照合する。
`frame` は判定時、`skip_frame` は検出時の番号。1行移動とも競合する場合は
`suspected_skip`、直下と選択行が明確に矛盾し競合もなければ `verified_skip`。
どちらも重複確定・追加入力・再送・逆補正なし。最後の確定枠を確認して手動で再開する。
実機で飛び越しを意図的に起こす必要はない。

入力なしの診断は長題の同じ枠で30秒間行う。固定位置の追跡率と自動収集の完走率は別に記録する。
以下はリポジトリ直下の PowerShell で、上記の `$cal` と Windows で実行可能な WUV を使う。
出力先は校正・承認資料と重ならない新規ディレクトリにする。

```powershell
$uv = ((Get-Content .env | Where-Object { $_ -match '^WUV=' }) -split '=', 2)[1].Trim().Trim('"').Trim("'")
$diag = Join-Path $env:LOCALAPPDATA ("sdvx-diag-" + [guid]::NewGuid())
& $uv run --isolated --locked --python 3.12 python -m tools.select_collection_marquee_diagnostic --calibration $cal --seconds 30 --out $diag
```

R45 の比較は同じ4枠曲を選び、**各回とも手動で NOV に戻してから**実行する。
`-Variants` を省略しても環境変数から読み込むため、関数内でプロセスの設定を一時解除する。
下の関数を定義後、例のうち1行だけを実行し、出力と停止理由を確認してから次に進む。
承認ありでは `$approvedJson` に別曲用の有効な承認 JSON のパスを設定する。承認なしで `[VARIANTS]` が出る、
または承認ありで出ない場合は F8 を押さず終了する。ログの表示は設定の読み込みを示し、
対象曲への例外適用までは意味しない。

```powershell
function Invoke-SelectComparison {
    param([ValidateSet(1,2)][int]$Count = 1, [ValidateNotNullOrEmpty()][string]$Policy)
    $previous = $env:SDVX_COLLECTION_VARIANTS
    try {
        Remove-Item Env:SDVX_COLLECTION_VARIANTS -ErrorAction SilentlyContinue
        $options = @{
            Mode = 'All'
            Count = $Count
            Calibration = $cal
            Out = Join-Path $env:LOCALAPPDATA ("sdvx-all-" + [guid]::NewGuid())
        }
        if ($Policy) { $options.Variants = $Policy }
        .\tools\Collect-Select.ps1 @options
    }
    finally {
        $env:SDVX_COLLECTION_VARIANTS = $previous
    }
}
# Invoke-SelectComparison -Count 1
# Invoke-SelectComparison -Count 1 -Policy $approvedJson
# Invoke-SelectComparison -Count 2
# Invoke-SelectComparison -Count 2 -Policy $approvedJson
```

各回の起動後にゲームを前景にして NOV を再確認し、READY 後に F8 を1回押す。
異常時は F9 で停止する。All 1 は第4枠で停止、All 2 は NOV へ戻ってから↓1回、
次曲の実在枠だけを確認する。復路での再保存や、停止後の追加キーがないことも確認する。

### Windowsで境界を確認する（各ビュー別）

1. 全曲ビューの末尾2曲前（残り3曲）を選択、NOVに合わせる。まずManualで1枚確認。
2. Down 2曲、All 2曲を別の隔離収集先で確認し、ReviewNewで開く。
3. Manual終了後、同じ -Out でDown/Allを再開し、厳格な重複確認・別表示で新規保存する条件を確認。
   第4枠が画面上にない曲ではNOV→ADV→EXH、架空の第4枠に移動しない。3枠→4枠・4枠→3枠、
   左右の長い曲名、右端の小表示を別々に確認。安定後All 10曲。
   明示承認した表示差の例外を使う場合、まずAll 1曲で実在4枠を保存・第4枠で停止、
   次に同じ先の再試行とAll 2曲で第4枠からの戻り・次曲送りを確認。
4. 末尾2曲前からAll Count=3：指定曲数到達で停止、次の↓なし。
5. 同じ開始位置からAll Count=4：3曲すべての実在枠が確定し、最後の↓でフォルダに着いたら
   「フォルダ境界を検出」で停止、フォルダ撮影0、到達後追加入力0。リストが先頭に直接
   循環するなら周回停止と記録し、境界停止と混同しない。
6. 楽曲パックでも1〜5を別々に実施。ロックや見えづらい行、フォーカス喪失、F9、
   Spout切断・送信元の新規通知停止の停止理由を確認する。まず模擬と短い監視下の試行に限定し、
   送信が停止した後に矢印が追加されないことを確認する。専用校正の追加や閾値調整は別検討。
   異常があれば停止後の最後の確定枠を手動で確認する。

## 保存・再開・台帳

収集先ごとにOSロックを使い、5枚の互換PNG（384×384、384×68、408×42、84×72、
488×112）を同じフレームから取り、meta.jsonと一時ディレクトリに書いて確認後に確定する。
BESTの画素も保持。壊れたフォルダ・不正な索引は次の画像を省略させない。
完全一致は元の全5枚のRGBと実在ファイルの再照合（`DUPLICATE EXACT`）。
ライブ安定収集では厳格な再撮影一致（`DUPLICATE RECAPTURE`）も区別して確認する。
同じ撮影方式・geometry・入力領域・同じ枠/レベル一覧、ジャケット中央344×344のRGB完全一致
（BEST表示を含む）、右難易度RGB完全一致、数字と3文字欄の字体・実位置整合が必要。
再撮影候補は小さな比較キーとパスで絞り、実ファイル・メタを再照合。
旧記録の入力領域が不明、スクロール/部分一致、異なるBEST、別の絵、破損や根拠不足では
再撮影一致としない。旧記録は完全一致のみ適用できるので、新規保存が発生する場合もある。
強制単発を使えば重複でも別素材として保持可能。既存素材は移行・削除しない。
古い8×8・絵・片方の曲名だけの一致では捨てない。撮影数と曲数を別集計する。
`collection-progress.json` は私用再開ヒント、最後の確定曲・枠、取得枠・明確空欄、
停止理由等を記録。確認済みの同一巡回曲では表示差にかかわらず実際に保存/重複確認した
枠と各パスを保持し、別の曲や再起動後の独立した巡回へ引き継がない。
収集を再開する前に最後の楽曲と不足枠を目視確認し、
必要なら同じ曲を再選択。F8は再度必要。以前のキー送信を再演しない。
中断した一時ファイルは成功扱いしない。過去原本・作業先は自動削除しない。
Spoutのログは収集先直下の `receiver-logs/log` に隔離。同じ保存先で再開でき、
既存ログは保持する。未知の構造やリンク・ジャンクションを含む収集先は拒否する。

ReviewNew は元の撮影ルートを読み取り専用にし、画像・metaの内容と集合、
校正・マスタ・設定・addonを照合。新しい隔離フォルダにPR4/5固定コピーを作る。
同一なら既存のレビューを再検証し再開、同名差替え/追加・削除/設定変更を検出したら
別ラウンドを作り古い判断を移さない。元撮影の変更は既に開いている固定コピーを
変更しない。固定コピー自体の変更はPR5の再検証で拒否される。収集ツール停止後に
ReviewNewを開始すること。既存PR1/4/5出力やリポジトリ内へ重ねない。
収集ツールは `round-*`（準備中を含むレビュー用の予約名）や固定コピー、その上位の
レビュー集合、専用ログディレクトリへの書き込みを拒否する。-Outには元の収集先を指定する。

```powershell
.\tools\Collect-Select.ps1 -Mode ReviewNew -Calibration $cal -Out $root
# 既存のPR4に既存addonと条件を使う場合は同じ値を指定
# .\tools\Collect-Select.ps1 -Mode ReviewNew -Calibration $cal -Out $root -Addon $addon -Condition jp
# GUIなしで固定集合と下書き作成のみ
.\tools\Collect-Select.ps1 -Mode ReviewNew -Calibration $cal -Out $root -PrepareOnly
```

PR5の[確認画面と台帳](select_review.md)の手順で非承認・要再撮影・未撮影・
実在しない第4枠・検証済み登録を区別する。Portal原文と譜面キーは従来のまま、
表示だけ完全な文字参照を一度展開する（例：`&#8364;omet popcorn` → `€omet popcorn`）。
原文・表示文双方を検索できる。同表示別キーは別項目、原文/キーは専用表示。
実登録は別操作、承認されていない画像を登録しない。画像・校正・metaや個人のログを
公開Gitに載せない。

## オフライン試験

```powershell
# 固定依存のPython環境。Windows側 .venv を置換しないこと
python -B -m unittest tests.test_select_collection_capture tests.test_select_collection_route tests.test_select_collection_integration
python -B -m unittest tests.test_select_portal_gui tests.test_select_portal_gui_edges
python -B -m unittest tests.test_select_collection_storage_edges tests.test_select_collection_r19_r20 tests.test_select_collection_r21
python -B -m unittest tests.test_select_collection_embossed tests.test_select_collection_badge_edges tests.test_select_collection_r23
python -B -m unittest tests.test_select_collection_r27 tests.test_select_collection_r28 tests.test_select_collection_r29 tests.test_select_collection_route_progress
```

合成画面のフォルダ境界・実キーなし・保存と再開・固定集合の変更・隔離PR1連携を
検証する。これらは実際のWindowsゲーム・Spout・GUI動作や独立評価の代わりではない。

### 移動根拠の再検証（R70〜R74）

レビュー対象の Draft HEAD と tree を手元で照合し、旧7枚校正・承認ファイルを
そのまま使う。値は今回のPR本文の検証済みHEAD/treeを使用する。

```powershell
git fetch origin codex/select-jacket-collection
git switch codex/select-jacket-collection
git pull --ff-only
git rev-parse HEAD
git rev-parse 'HEAD^{tree}'
```

1. 各系統で上記の `-ObserveDown` を新規出力先で実施し、
   `[PASSIVE_RESULT]` と目視がともに1行移動を確認した場合だけ次へ進む。
2. DownとAllを別々に `-DiagnoseOne` で確認。Downは旧選択・直下・2行下の
   ジャケットの対応と、移動元フレームが新しい候補の固定・安定に含まれないことを確認。
   AllはNOV→ADVのみ。途中のNOVと到着ADVそれぞれの3欄の連続性、
   上下行と到着後の安定を確認する。操作IDは1つ、要求保持時間は全方向12ms。
3. 単発診断が期待どおり終わった系統のみ通常のDown/Allへ進む。
   判定不明・矛盾・実際の移動との不一致があれば、その系統は停止してログを確認する。

`displacement` は同一映像中の0/1/2行仮説（絵と文字は別々）、
`pane_states` は欄別の固定候補／スクロール確認／未確定および先頭候補、
`pane_comparison` は同種欄の変化候補を示す。受動観測のみ先頭候補探索を有効にし、
通常自動入力経路では既存の追跡結果を再利用する。これら単独では保存・入力を認めない。
`horizontal_intervals` は横移動の区間照合、`stationary_failure_detail` は最初の
静止証明失敗と実際の比較差分、`verification_rejection` は送信前の拒否段階・保持行を記録する。

R75〜R77の再検証では、単発診断と目視の照合時に以下も確認する。

- Downで左・右の固定曲名の片方だけが旧表示の間は、移動量が正しくても
  `mixed_titles` として保留し、混在した画像を保存しない。
  期限内に一貫した表示を確認できなければ停止する。
- Allの途中の元枠で判読できる欄の連続性が失われた場合、
  `horizontal_intervals.echo_conflict` に最初の破綻箇所を保持する。
  後の始点・終点の一致で許可を復活させない。読取不能の途中画面とは区別する。
- Downで、移動前に保持した2行下が移動後の直下と明確に矛盾する場合は
  `rows.below.result` と `conflict` を確認する。欠落・未確認と矛盾は別扱いで、
  一度確定した矛盾は同一操作内で解除しない。受動観測も同じ停止条件を使う。

これらの矛盾で停止した系統は次の入力を試さない。合成試験は実ゲームでの
発生頻度・実キー消費・実際の移動量を保証しない。

R78〜R79の再検証では、明度差を含む旧表示の混在も `mixed_titles` として
保留されることを確認する。固定欄の字形が旧表示と一致する根拠は拒否専用であり、
撮影・入力に必要な位置証明は従来のまま。最初の混在フレームは移動先候補・
安定期間に含めず、矛盾が明確な周辺行より優先しない。

AllのNOV→ADVでは、途中の判読可能なNOVの上下行または全レベルの明確な矛盾を
`horizontal_intervals.echo_conflict` の最初の取得番号・時刻・対象行
(`row_conflicts`)・枠ごとの比較値 (`level_changes`)で確認する。
正しいADVへ戻っても保存や次の入力を認めない。判読不能・未確認と明確な矛盾は
別扱いである。新しい出力先で受動観測→単発診断の順に確認し、実機で根拠が
確認できない場合は通常巡回を保留する。

R80〜R81の再検証では、右曲名欄の端や独立した状態表示に明度差があっても、
左旧曲名・右新曲名の混在を候補固定・安定・保存に使わないことを確認する。
固定字形の照合と状態欄の分離は保留根拠としてのみ使い、通常の位置証明や
重複・承認の条件は維持する。真のスクロール、判読不能、一時的な混在は区別し、
一貫した新表示が確認されるまで次の入力は行わない。

Allの横移動では、途中の判読可能な元枠における文字欄の明確な逆行・矛盾を
`horizontal_intervals.echo_conflict` で確認する。非文字領域の明度差で
負の根拠を消さず、逆に差があるだけで全例を矛盾としない。正常な終点に戻っても
同じ操作で確定した矛盾が残っていれば保存・追加入力は禁止する。
合成試験と実機の発生頻度、ゲーム側のキー消費は別扱い。

R80の追加検証では、独立した緑色の状態表示の縁に弱い緑成分が残る場合も、
空白・字形・背景の分離と強い緑の字形への隣接がすべて確認できた場合だけ
混在保留用の補助マスクを使う。白い文字の侵入、接触、不明な孤立画素は
この補助判定では除外しない。通常の位置・同一性、重複照合、保存画素は不変。
混在後に整合した表示に戻った場合は、その時点から新しく安定確認する。

R82の追加検証では、横移動中に正の連続性が失われた場合も、同一操作内で
連続して取得した同じ元枠の判読可能な表示間に明確な逆行がないかを別に確認する。
欠測・別枠・取得時刻の逆行・世代変更をまたぐ連続比較は行わない。
送信直前との比較も維持し、最初の矛盾を
`horizontal_intervals.echo_conflict` の比較元・比較先取得番号、時刻、欄、
`panes` 内の移動量で確認する。正の連続性を復活させたり、
新しい保存・入力の許可を作ったりしない。一貫した順方向の通常対照とは区別する。

R80の再修正では、緑色がごく弱くなった縁を色差だけで判定しない。
独立した状態欄の背景・空白・字形が確認され、弱い緑の色差が赤青の
偏りより明瞭で、より強い緑の連続した字形の複数画素に直接接するときに
限り混在保留専用の根拠に加える。孤立点、白／無彩色、離れた文字、
余白や背景の不成立は許可しない。通常認識・保存・承認・重複の判定を
変更せず、一時的な混在を候補固定に使わない方式を維持する。

### Windows単発診断：切替中の候補と取得待ちの再確認

通常巡回は実機再評価まで保留する。直近の単発診断で、Downの移動・保存・
最終行認定、AllのADV初回認識・連続証明・保存許可はそれぞれ別の段階だった。

- Downで移動元の右一覧に区別できる保持行があり、切替画面の新しい枠・曲名を
  読めても直下の移動先がまだ裏付けられない場合は `candidate`（仮候補）。
  固定・安定時間・保存には使わない。同じ操作で最初の仮候補を保持し、送信直前の
  基準時刻から400ms以内に独立に裏付けられた到着だけを新しい基準にする。
  仮候補を後から期限外の一致で救済せず、`arrival_expired` で停止する。
  既存の行情報不足時の厳格なフォールバックと、飛び越し・混在・矛盾の拒否は維持。
- DownおよびAllの横移動の到着待ちでは、読取可能な元枠の処理時間も既存の
  50ms取得周期に含める。Downの元行・送信直前照合では、完全なDetector処理で
  確認済みの正規化入力と、その全判定領域がRGB完全一致する新規取得のみ認識結果を
  再利用できる。取得順序・時刻・幾何・世代・毎フレームの矛盾検査は省略しない。
  判定領域が異なれば新しい画面として認識する。単発診断に限り、
  直前の完全認識由来の枠・難易度パネルのRGBが完全一致した場合はパネルOCRのみを
  再利用する。UI、楽曲、タイトル3欄、周辺行の判定は新規取得から行い、
  パネルが変化した場合、幾何・校正・認識由来が一致しない場合は通常認識する。
  通常巡回・保存中のキュー処理の認識経路は従来通り。
  350ms鮮度上限、400ms照合期限、全方向12ms、再送禁止は不変。
  `[MOVE_POLL]` は単発診断の取得時間、待ち開始までの処理、要求待ちと実待ちの
  数値記録（最大64件、処理終了後に出力）。`recognition_ms` と `arrival_ms` は
  認識と到着検査の内訳、`recognition_reused` は全判定領域の完全一致に基づく再利用、
  `panel_ocr_reused` はパネルのみの再利用。両者を区別する。
  `[OP]` の `pre_send_timing_ms` で送信直前の検査内訳も確認する。
  `row_outcome=verified_one_row` と
  `adjacent_matched` は別。保存が成功し `count_limit` で終わっても未認定の
  1行移動を成功扱いしない。取得時刻固定で期限外の場合は認定を緩めない。
- Allの横移動では、`first_valid`（最初の判読可能な移動先）と `pin`／`basis`
  （固定基準）、`static_reference`（静止証明の基準）を分けて確認する。
  `first_raw_difference`、`first_nontext_difference`、`stationary_failure_detail`、
  `first_rejection`、`decision_comparison` は別の観測。静止証明が未成立でも
  画像差を記録するが、許容幅を広げたり終点一致で失った連続性を復活させたりしない。
  `[START_EVIDENCE]` の stage が initial か arrival かを確認する。
  `quality.state=pending` は送信直前の確認済み画像との関係から低精細の可能性を
  独立に確認した段階で、保存安定には数えない。同じ操作内で文字3欄・全レベル・
  周辺行の連続性と画像の精細化を別々に確認できた場合だけ、1回に限り新しい画質
  安定窓を開始する。`refined_candidate` と `ready_at` を初回到着と区別し、精細化後の
  実際の同一フレームの5領域を保存する。粗いまま・判別不能・矛盾があれば停止する。
  低精細の確認待ちで独立にリンク済みの場合、移動元枠の単調な減光を
  外側の照明帯、両桁の勾配・形状、直前と初回の両比較で裏付ける。
  曲名の表示位置が切り替わり区間リンクを失った場合も、確定済み保存元から
  送信直前までの追跡・両隣接行・実際の元枠連続観測、新規到着の独立した
  取得を確認し、保存元との厳密な実画像重なりと送信直前の実画像で
  新たに見えた各文字欄の字形を全域で裏付けられる場合に限り、
  既存の直接比較経路で減光を精細化審査に使用できる。区間リンクは不成立のまま、
  推定周期・合成文字・古い追跡IDを保存や入力の許可へ転用しない。
  この経路では元枠の原RGBが初回・直前それぞれに対して同一または既存減光証明を
  満たし、送信前の確認済み中央画像の原寸一致と精細化を必要とする。
  非選択枠を除外せず、通常の桁照合は従来通り。精細化後は新規の通常安定窓が必要。
  最初の減光成立前も、例外的な直接reset経路では初回から直前の受理フレームと今回まで
  の操作内連続性を必要とする。350msを超える取得間隔、比較前提の喪失、初回または
  直前との原RGB減光の未確認で根拠を失効させ、低精細の中間画像を新たな減光起点に
  置き換えない。通常の直接・区間照合を一律に変更せず、安全停止後の再送はしない。
  `quality.reset_quality_revocation` の `observed` (sequence/at)、`reason`、
  `previous_accepted`、`failed` はこの経路の最初の失効時点と理由を保持する。
  `quality.checks.direct_reset_prerequisites` で各前提の成否を区別し、比較不能と
  比較の結果が矛盾した場合を混同しない。
  `quality.arrival_checks.reset_quality_support` は独立した条件の成否、
  `quality.checks.departed_glow_path` / `departed_glow_not_evaluated_reason` は
  比較候補経路と未実行理由、`direct_reset_fade_proof` は両比較の原RGB判定、
  `refinement_path` は成立した精細化経路を示す。
  `quality.arrival_checks` と `quality.checks` で送信直前・保存済みの比較起点、
  連続性、周辺行、画質比較の各条件を分離する。未評価は null、失敗は false。
  単発 All 診断では `quality.checks.departed_glow_comparisons` に、条件が
  成立した移動元枠の固定初回・直前受理フレーム・今回の sequence/at と、
  両比較の原RGB単調性、外側帯の各色ピーク、二値境界の変化数、連続性の
  証明可否を分けて記録する。各変化列の `x`、`crossing_y`、`flow_missing_y`、
  `neighbor_missing_y`、`unsupported_y`、`first_zero_y` は levels.png 内座標
  （外側帯の最終行から変化点までの最初のRGB差0行、なければ null）。
  `fade_proof` は従来の減光条件全体の結果であり、`digit_unchanged` とは別。
  混在/逆方向や比較不能な場合は列証拠を未評価とする。丸めによる差分途切れも
  独立した字形変化もあり得るため、この診断だけで許容幅を拡大しない。
  初回との一致で直前の矛盾を解除せず、既存停止条件・通常巡回を変えない。
  文字欄の連続性が不明な場合、ジャケットが復元しても精細化による保存を許可しない。
  画質確認は400msの到着照合とは独立した拒否条件。期限を超えた元枠の再観測や
  期限外の移動先でも、比較可能な送信直前画像から低精細化を確認すれば保存・次の入力を
  許可しない。期限外の精細化で新しい到着証明は作らない。直接一致・追跡一致の最終
  保存候補も低精細化を確認する。`quality.first_arrival` は最初の対象枠の取得、
  `within_arrival_deadline` はその時刻が期限内か、`reason` は画質判断の理由。
  `ordinary` は低精細化を独立に確認していない通常経路（画質の絶対評価ではない）。
  難易度固有の別絵を一律に拒否せず、画像の一致だけで曲の同一性を決めない。
  `saved_or_checked_frame`、`last_confirmed_frame`、送信直前の `source` と
  `final_pane_matches` はそれぞれ別の確認基準。最終観測の枠は `last_observed`、
  保存／重複確定の枠は進捗の `last_confirmed` を参照する。
- 右一覧の曲名帯の位相差で同一文字列の一部が表示されている可能性がある場合、
  `phase_candidate` は完全な固定別タイトルでも共通部分があれば発生する仮説で、単独では
  矛盾を解除しない。同一の移動先行役割・独立した1行移動の配置・鮮度350ms以内の
  直前観測による実際の文字移動を検証できた場合だけ `phase_ambiguity`（未確認）を
  保持し、行の一致を証明する情報にはしない。静止画像の反復や元行の再観測で新たな
  移動根拠は作らない。横移動や役割の時系列根拠のない比較は固定別タイトルの
  矛盾を拒否する。飛び越し・途中の矛盾を後続一致で解除せず、未確認の文字を
  絵だけで保存許可に使わない。
  画面の実際の移動量の目視回答と、保存数・重複確定数は別々に記録する。

必要な場合だけ、新しい出力先で単発診断に `-CaptureMovementFrames` を追加する。
旧7枚校正・承認ファイル・入力解像度と回転は再試験前に確認する。まず
`git pull --ff-only` で作業ブランチを更新し、報告されたHEADとtreeを照合する。
同じ出力先は再利用しない。

```powershell
# $cal は従来使っている校正JSONのパス。$base はローカルの検証用ディレクトリ。
$run = Join-Path $base ("down-" + [Guid]::NewGuid().ToString("N"))
.\tools\Collect-Select.ps1 -Mode Down -Count 2 -Rotate 90 -Calibration $cal -Out $run -DiagnoseOne -CaptureMovementFrames
$run = Join-Path $base ("all-" + [Guid]::NewGuid().ToString("N"))
.\tools\Collect-Select.ps1 -Mode All -Count 2 -Rotate 90 -Calibration $cal -Out $run -DiagnoseOne -CaptureMovementFrames
```

移動元・最初の仮候補・最初の判読可能な到着・最初の非文字差・最初の静止証明失敗・
最初の拒否・最後の観測のうち実際に存在した最大7フレームについて、同一フレームの
収集用5領域の原本PNGを `movement-frames.zip` に保存する。判読不能で領域がない場合は
manifestで区別し、全画面や送信元名・ローカルパスは含めない。アーカイブは単発診断
専用・明示指定時のみ・入力解除と処理終了後に書き込み、既存ファイルは上書きしない。
画像はローカル検証専用でGitHubに添付しない。失敗・不一致時は通常巡回せず停止し、
数値ログと必要な画像を非公開で確認する。実機での画像差の原因はこの模擬試験で断定しない。

### 移動検出・表示安定・撮影判定の比較（実際の採否は現行のまま）

単発診断と受動観測に限り `-CompareMovement`（Python CLI
`--compare-movement`）を明示できる。通常のDown/Allでは指定不可。
**比較結果を操作・保存・停止や次キーの許可に使わない。** 実際の操作は
従来と同じ判定、最大1キー（受動は0キー）、12ms、F9、停止後の手動確認を守る。

|方式|到着候補|安定・撮影審査|
|---|---|---|
|A|従来の送信直前取得＋400ms|実際の結果|
|B|正常解放完了＋400ms|同じRoute/Walk・同じ取得の再評価。起算点のみ比較|
|C|正常解放完了＋400ms|局所候補を先に観測、全認識・画質・同一性成立後200/300ms|
|D|正常解放完了＋1000/1500ms|Cと同じ条件・同じ200/300ms|

局所候補は右一覧の同一フレーム0/1/2行配置、または左の選択枠と右バッジの
独立した一致のみ。共通絵、行不足、空白、別の選択枠、UI未成立は別扱い。
撮影相当には既存の厳格なRoute/Walk・3欄・全レベル・周辺行・画質・
個別承認・重複確認を通す。低精細のままでは撮影相当を出さず、途中の矛盾・
復活禁止を保持する。実際に撮影するのはAのみ。復路・重複は再保存しない。
C/Dは同一取得の局所候補または厳格な代替根拠、詳細・同一性・画質・
鮮度が揃った後だけ、独立した仮Walkの安定期間に算入する。各設定の安定計時と
仮撮影は同じ安定窓を用いる。回復可能な欠測では窓を切り、元の到着期限・
操作期限を更新しない。失効した追跡や明確な矛盾は操作全体に保持する。
横移動の仮撮影・復路・重複判定後も、送信前に保持した直上・直下の行を
新規の判読可能な取得と照合する。初回の移動先で欠測しても元の行は失わず、
明確な矛盾なら上下別の理由で撤回する。元の根拠がない行を後から追加しない。
`provisional_capture_at` はその時点の仮撮影、後続の矛盾で撤回する場合は
`capture_possible_at` を空にし `first_failure` を残す。`post_capture_confirmed_at`
は仮撮影より後の別取得による確認のみ。復路・重複の確認は
`post_no_save_route_confirmed_at` として仮撮影に含めない。次キー直前の二重確認を
再現できない区間は `next_key_permission=not_evaluated` とする。期限を採用する決定ではない。

取得時刻・解放成功の完了時刻・処理時計は別。失敗、再解放、時刻欠測、
取得世代・時刻異常、映像欠測は成功判定にしない。従来の350ms鮮度・
必要な観測間隔・操作上限5秒は維持。受動では手動キー時刻不明なので
期限付き比較・撮影相当を出さない。

単発の自動入力診断は実際に使った取得のコピーを最大64件／生画素見積り320MiBまでメモリに保持し、
実入力を解除した後で局所画像解析と比較を行う。追加のSpout取得、
比較による画像保存・キー送信はない。上限・欠測等で観測が不完全な場合は
`observation_incomplete`、現行停止後の未観測は `observation_unavailable`。
取得時刻を延長したり、停止後の画像を補って成功扱いにしない。

`[MOVE_COMPARE]` に操作ID、取得ID・時刻、同一世代、局所候補・根拠、
詳細認識、各方式の安定開始/完了、仮の撮影可否・矛盾と初回失効、
A実保存・API結果・停止理由、バッファ上限・コピー/解析負荷を記録する。
Bの `detail_ready_at` は旧枠の残像を含めず、期待する移動先の詳細認識に限る。
横移動では `right_badge_calibration`（期待枠・レベルごとの有効見本の有無）と
各取得の `local.detail.right_badge_diagnostic`（実測値・測定理由・未確認理由）を
別に出す。2桁のレベル見本は一体として扱う。校正範囲外・校正不足によるC/D候補の
未成立は `calibration_outside` / `calibration_incomplete` で期限不足と区別し、
現行停止後の観測不足や既存の安全停止は上書きしない（`arrival_blocker` は補足）。
既存校正・閾値・実経路は固定し、見本の抜き戻し対照はオフライン合成に限定する。
従来の `[OP]`、`[MOVE]`、`[MOVE_POLL]`、`[PASSIVE_RESULT]` はそのまま。
受動の手動操作は目視回答と比較し、入力回数や解放→到着分布へ混ぜない。
ログ、画像、校正、作業パスは非公開。

```powershell
# 前回と同じ .env (WUV)、7枚校正、送信元と回転。各試行で新しい出力先。
$run = Join-Path $base ("P-" + [Guid]::NewGuid().ToString("N"))
.\tools\Collect-Select.ps1 -Mode Down -Count 2 -Rotate auto -Calibration $cal -Out $run -ObserveDown -CompareMovement *>&1 |
    Tee-Object -FilePath "$run.log"
# 受動観測結果と目視1行が一致した系統のみ、本人が次を判断。
$run = Join-Path $base ("D-" + [Guid]::NewGuid().ToString("N"))
.\tools\Collect-Select.ps1 -Mode Down -Count 2 -Rotate auto -Calibration $cal -Out $run -DiagnoseOne -CompareMovement -CaptureMovementFrames *>&1 |
    Tee-Object -FilePath "$run.log"
$run = Join-Path $base ("A-" + [Guid]::NewGuid().ToString("N"))
.\tools\Collect-Select.ps1 -Mode All -Count 2 -Rotate auto -Calibration $cal -Variants $variants -Out $run -DiagnoseOne -CompareMovement -CaptureMovementFrames *>&1 |
    Tee-Object -FilePath "$run.log"
```

READY→F8を押して離す。受動は手動↓1回、目視結果（0/1/2行以上/不明）の訂正を別記。
単発はD=↓、A=NOV→ADVの→を最大1回。不一致や異常はF9、再送・逆補正なし。
試行のSHA/tree、目視、実保存数と比較候補を別記し、
`$run.log`、collection-progress、movement-frames.zip（存在時）を手元に保全する。

公開の生成試験は `python -B -m unittest tests.test_select_collection_shadow`（モデルと局所
画像判定）、`python -B -m tests.test_select_collection_shadow_timing --benchmark`（実
`run_auto`＋偽時計/偽キー）、`--save-benchmark`（認識と保存負荷を注入）で比較できる。
モデルの集計JSONは `python -B -c "from tests.test_select_collection_shadow import benchmark; import json; print(json.dumps(benchmark()))"`。
モデルでは厳格判定の合成済み事実を入力するため全経路試験とは区別する。
Bの従来fallbackは到着候補の期限を超えても別の既存根拠で撮影相当を認める場合がある。
そのため期限内候補数と厳格仮撮影数の分母・意味は別に報告する。


### P2受動観測の追加ローカル収録（比較以外に明示指定）

次の本人実機確認は P2 受動一回のみ。通常操作は引き続き保留。

```powershell
# 最新の最終検証コメントで指定された完全HEAD/treeと旧7枚校正を最初に照合。
# $cal / $base は従来のローカル校正・検証先。WUV・回転・送信元を維持。
$run = Join-Path $base ("P2-passive-" + [Guid]::NewGuid().ToString("N"))
.\tools\Collect-Select.ps1 -Mode Down -Count 2 -Rotate auto -Calibration $cal -Out $run -ObserveDown -CompareMovement -CapturePassiveFrames *>&1 |
    Tee-Object -FilePath "$run.log"
```

`-CapturePassiveFrames` / `--capture-passive-frames` は `-ObserveDown` 時のみ有効。
F8を押して離して `[PASSIVE]` 後に手動↓を一回。Aは従来通り最初の行矛盾や
飛び越しで停止し、Aの判定・保存・入力・B/C/Dの比較には後続を加えない。
記録だけを初回の5秒枠内で継続し、F9/Ctrl+C・失焦・途絶・鮮度不良・
取得世代や順序異常で終了。比較指定だけでは記録を延長しない。
`[PASSIVE_RESULT]` をAの決定、`[PASSIVE_RECORD_RESULT]` を記録専用の終了と分けて扱う。

`passive-frames.zip` には右一覧の正規化座標 (568,675,1056,1460)、上下・2行下、
選択枠と行境界を含む原画像領域を、最大5つの重要な取得（元、初変化、初矛盾、
後の静穏候補、最後）について保持。位置補正した画像を保存しない。各取得のsequence、
取得・処理時刻、A/記録専用の区別、正規化、行ピッチ174、固定座標比較と
共通縦ずれの診断をmanifestに記録。静穏候補は移動や撮影の成立を意味しない。
未収録・欠測・上限による診断不足は明示する。書込みは観測終了・disarm後のみ、
既存ZIPを上書きしない。記録は人の調査専用で自動収集のC/D/E許可に使わない。

Aの受動観測中は、同じ取得・同じ切り出し範囲・反転・回転に限って、比較用切り出し、
A認識、右一覧収録で正規化画素を共有する。次の取得には持ち越さない。
記録指定時はmanifestの `poll_timings` にA観測中の各pollを最大101件記録し、
上限を超えた件数を `omitted_timings` に記す。記録専用の延長区間は含めない。
取得番号ごとに取得、比較用切り出し、A認識、行照合、3欄追跡、右一覧収録、
次の取得前の待ちなどの実経過時間（ms）を分ける。共有する変換時間は最初に
変換した段階に含まれる。途中停止などで到達しなかった段階は値を持たない。
50msの待ちは処理後に加わる。各段階の時間は入力遅延を示さず、判定にも使わない。
方式Eの鮮度350ms・取得間隔400ms・処理を含む5秒期限は別々に確認する。

左ジャケットの原寸が必要な場合のみ、上記3指定に
`-CapturePassiveJackets`（Pythonは `--capture-passive-jackets`）を追加する。
既定では左画像を診断ZIPに含めない。観測終了・disarm後に、元の観測と比較バッファから
`source`、右一覧の静穏候補 `stable_after`、`last` の同一取得の左384×384を
最大3枚、各段階の `jacket.png` として非公開ZIPに保存する。追加取得は行わない。
manifestの `jacket_diagnostics` に取得番号・取得時刻、中央344×344のRGBハッシュ、
画質再計算値を記録。世代・番号・取得時刻・幾何設定が一致しない画素は使わない。
同一取得は `same_acquisition` の `same_as` を参照。段階なしは `stage_missing`、
画素なしは `pixels_missing`、診断失敗は `diagnostic_failed`。欠測を他の取得で補わない。
同じ番号の方式Eの記録と照合する。事後の再計算だけではEの評価・保存許可を意味しない。
絵柄と低解像度表示を切り分けられない場合は、同じ版の絵の出所と寸法が分かる
無加工の原寸参照を別途用意して比較する。実測ログ・全画像・校正はローカルで保管する。

本人の目視移動と比較し、未確認ならD2/A2や通常巡回へ進まない。
ログ・collection-progress.json・passive-frames.zip・目視回答（後日訂正可）を手元の
非公開ZIPにまとめる。公開・コミットしない。固定版の案内はPR最新最終報告を参照。

### 比較方式E（自動採用なし）と明示「撮影のみ」

`-CompareMovement` に Method E の独立評価を追加。`[MOVE_COMPARE].method_e` で、
移動開始、定位置・行移動量、領域ごとのMAE（移動元・直前・安定窓先頭）、画質、
撮影可否、仮紐付け、続行候補を分ける。同一フレームの共通縦ずれは右一覧の複数の
境界と絵で照合し、補正は評価だけ、撮影画像は加工しない。文字が不足しても撮影可否と
曲の確定を混同しない。真の矛盾・2行飛び・逆方向・欠測・取得異常・画質逆行は保留/停止。
到着窓は正常解放から400/1000/1500ms、安定窓は200/300ms・最低3新規取得の比較用。
手動キー時刻不明の受動では解放起算も撮影可否も出さず移動結果だけ。比較はA〜Dと
同じ保持済み時系列（明示記録の後続はEのみ）を再生し、実保存、重複、送信、次操作を
増やさない。区間を欠いた場合は未評価。合成の精細化・静止等の判定は実ゲームの全画質・
ロック/未所持の画面を保証しない。実機で共通領域が曖昧なら採用しない。

受動Downでは右一覧が一意に1行移動して定位置で安定し、選曲画面・譜面の整合が
確認できれば、画質不足でも `movement_only_quality_unverified` として移動を記録する。
仮撮影・続行の候補にはしない。受動観測は開始からA停止後の明示記録まで、元の5秒以内で合計最大101取得。
開始時から正規化後の必要領域だけを保持し、合計320MiBを超えない。
`buffer.retained` はA観測中の保持取得数、`buffer.bytes` はその画像の保持量、
`method_e.active_evaluated` はそのうちEが評価した取得数。停止後の取得はEだけに渡す。
期限外の新規画像は比較に使わない。最後の窓内取得から期限までの途絶が400msを超える場合や、
窓内の画像の処理が期限を超えた場合は確認済みにしない。方式Eの処理完了時刻は、
A観測中は行照合・3欄追跡を終えた時点、A停止後の記録専用区間は比較用画素の
保持を終えた時点に、取得と同じ単調時計で記録する。完了がちょうど5秒なら期限内。
直後の待ち・ZIP書き込み・事後解析は含めない。A〜Dの比較には従来の時刻を使う。
連続して同じ画素でも
取得時刻と連番を別々に照合する。`record_only_retained` は保持取得数、
`record_only_images` は保持した画素セット数、`record_only_evaluated` はEで評価した取得数。
欠落・上限超過や終端の観測途絶では確認済みにしない。

Eと撮影のみの画質判定は、中央のコントラスト・強い輪郭の量と分布に加えて、
縦横の階調変化と補間による周期性を調べる。縦方向の周期から拡大前の高さを推定し、
中央344角だけの拡大と、384角全体を拡大して中央を切り出した場合の両方を検査する。
外周の画素は使わない。RGB画素が補間と丸めで説明できる場合は
`bilinear_enlargement_detected` または `bicubic_enlargement_detected` で保留する。
`quality.resampling_fit` に補間法、推定元高さ、出力高さ、切り出し開始行を記録し、
線形補間のときは従来の `quality.bilinear_source_height` にも推定値を残す。圧縮・加工を伴う全ての拡大画像を
検出できる保証はない。初めから精細な画像も評価できる。
`quality.checks` に個別の判定、`direction` に比較方向、`reference_sequence` に
比較元の取得番号を記録する。精細化後は新しい安定窓で確認する。F8解放境界の
新規取得は固定した譜面との矛盾を確認し、解放後の安定枚数には含めない。

方式Eの横移動中、元枠または移動先で右一覧が一時的に上下しても、複数行の境界から共通のずれが一意に求まり、
譜面情報を読める場合はレベル一覧と周辺行の明確な矛盾を保持する。後続の表示が正常でも、
最初の矛盾の取得番号と時刻を保持し、仮撮影・続行候補にはしない。ずれだけでは停止せず、
補正した行を撮影可能と判定する根拠にも使わない。

次は別試験の手動単発。通常Manualとは別指定。新規/旧対象のフォルダを確認し、
本人が適格な選択画面で明示的に撮影する。1譜面ずつ。自動入力は0回。

```powershell
.\tools\Collect-Select.ps1 -Mode Manual -Once -CaptureOnly -Calibration $cal -Out $root
.\tools\Collect-Select.ps1 -Mode ReviewNew -Calibration $cal -Out $root
```

Python は `python -B -m tools.select_collection --mode manual --once --capture-only --calibration <校正> --out <収集先>`。
`--capture-only` は既定OFF、Manual + Onceの確認済みライブSpout限定。
Screen/Input/ForceOnce、診断、Down/All、比較と併用不可。READY後にゲーム前面でF8押下/解放、
新規取得・安定・枠・数字・画質・同一画面を確認。F9/失焦/供給断/保存失敗で停止。
旧版の送信器を生成せず、収録5画像は同一取得の原本。低画質・枠/明確な文字矛盾、
選曲UI不明・フォルダ・混在は不適格。タイトルの根拠不足のみ手動紐付けに渡せる。

`capture-only/capture_*` の専用PNG名と必須 `capture.json` は通常PR4入力と互換でなく、
旧版は普通の撮影として取り込めない。完全一致のみ重複扱いし、別絵/BEST/枠を残す。
`capture-only-progress.json` は撮影のみ・重複・不適格・次の手動位置のヒント、
通常収集の確定曲/枠/再開位置を埋めない。ReviewNewの固定集合で「撮影のみ・未紐付け」
を選択、5画像・理由/取得順・候補/距離を確認し、候補なしも公開マスタの実在譜面を検索。
実在キー・枠・全レベル・警告と理由を個別確認するまでは書き出し、登録、既確定譜面の
網羅に数えない。承認後も他枠の推定元・一括承認にはしない。原本と同一取得の
タイトル画像は提示するが、別時点の断片を合成しない。別途断片収録はない。
登録・Portal送信・既存addonの書換えは行わない（ローカル書き出しと本人の確認のみ）。

### Linux隔離回帰の段階

日常の短時間確認例（本番操作なし）：

```sh
py=.venv-agent/bin/python
"$py" -B -m unittest tests.test_select_collection_route.Safety.test_cached_and_pre_arm_frames_not_counted tests.test_select_collection_route.Safety.test_regressed_sequence_or_timestamp_stops tests.test_select_collection_route.Traversals.test_adjacency_mismatch_stops tests.test_select_collection_marquee.LoopTests.test_both_fragments_required_even_common_prefix tests.test_select_collection_continuous_driver.ContinuousCollector.test_shared_fixtures_preserve_phase_overrides_and_detector_isolation
```

対象機能回帰：`tests.test_select_collection_e`、`tests.test_select_collection_passive_archive`、
`tests.test_select_collection_storage_edges`、`tests.test_select_review_capture_only`、比較は
`tests.test_select_collection_shadow`・`tests.test_select_collection_shadow_driver`・`tests.test_select_collection_shadow_timing`。
共有合成準備の回帰：badge_edges/capture/r27/r32/r34/r39/r40/tracked_route/continuous_driver/r45/r46。
既存個別IDと異常系を削除しない。最終検証は各モジュールの隔離実行とmiscを両Pillow版で：

```sh
for f in tests/test_*.py; do "$py" -B -m unittest discover -s tests -p "${f##*/}" || exit; done
"$py" -B -m unittest discover -s misc
```

Windows `make test` はWUVを介するmisc側の試験。Linuxで同じコマンドを装わず依存固定の
隔離Pythonからmiscを実行した結果、tests発見、実機/GUIの確認を別報告する。

### 保存・入力を行わないハッシュ比較

`tools.select_collection_hash_compare` は保存済み資料を比較するための独立した
Pythonモジュール。収集経路からは呼ばない。ハッシュを含む戻り値は非公開で扱う。

- 正立RGBの `compare_rows(before, after)` は右選択行の変化と、選択・下・下2から
  上・選択・下への対応を測る。同じ146×88領域の縮小RGBと16×16平均ハッシュを
  併記する。行位置と文字を使う方式Eの判定は維持し、距離だけで移動を決めない。
- `horizontal_evidence` は方式Eの読取結果2件と枠差±1を受け取る。レベル一覧の
  一致は横移動の必要条件。空欄と未読を分け、選択枠、右バッジ、左右の曲名と
  アーティストを確認する。成績やクレジット、絵柄だけでは曲を特定しない。
  EXHと第4枠の文字矛盾は手動確認に残す。[事前承認](select_collection_variants.md)
  は従来のAllの範囲のみ。下移動に流用しない。
- `compare_stream` には元画面と取得順の「画面・取得情報の辞書」の組を渡す。
  元の世代・連番・取得時刻・処理時刻・新規性・連続性と操作時刻が必要。
  欠測や打切りは `incomplete=True` とし、静止画を複製して列を作らない。
  方式Eの停止・期限を共有し、到着後の同一枠で両ハッシュ、画素と文字の安定を確認。
  `hash_movement` は比較上の移動、`hash_review` は強い輪郭と曲率の条件だけを
  外して補間等を再検査した手動確認候補。受動下移動では候補を出さない。
  安定したぼけでも候補に残り得る。曲の紐付け、保存、次操作の許可には使わない。

#### 校正と画質の比較結果を読む

- 静止画は両端の `badge_evidence` を別々に確認する。時系列では `source_badge`
  と各取得の `badge_evidence` に一致・未確認・矛盾、理由、枠と数字の校正範囲を残す。
  未確認でも範囲外と範囲内の読取不能は区別する。出発不成立は `veto` に理由を返し、
  `profiles` は空。到着の右が未確認でも方式E単独の結果が出ることがある。
- 各設定の `quality_comparison` は、同じ到着、取得列、右一致、文字・画素、
  ハッシュ安定、前曲残りの除外を満たした窓でのみ、現行画質 `current` と
  比較案 `relaxed` を対にする。精細化で両方の窓を開始し直す。受動、欠測、
  停止、安定不足などの比較不能は `None` とし、画質保留の分母に含めない。
  方式E全体の候補は `e_candidate`。ぼけた画像の通過、提案先の変更、
  登録の正誤は別々に集計する。
- 行比較は出発・到着それぞれの選択行を0として `source_row` / `current_row`
  を記録する。画像の組と選択中の行は呼出側で区別する。`fixed` は固定座標、
  `registered` は到着側に共通の縦補正 `offset` を適用した距離と方式Eの絵柄判定。
  補正不能・行欠測は `None`。補正後の一致だけでは移動完了にしない。

#### P2受動の停止後集計案（未実装）

現行の左保存は出発・安定後・末尾の最大3点で、移動後は最大2取得。
ZIPだけでは3取得以上の安定窓を再現できない。将来は明示指定時だけ、
入力解除後に比較用メモリを解放する前に、出発観測と既存の保持画素で集計する。
出発の全画面を再構成せず、既存の出発行・5領域と判定根拠を使う専用の読取処理が必要。
観測開始、世代、取得番号・時刻、処理完了時刻、新規性、間隔、幾何設定、校正、
停止理由と期限を照合し、A稼働中と停止後の記録専用区間を区別する。
同一取得の5領域、行対応、タブ、枠・数字、文字、画質、両ハッシュの変化を調べ、
設定別の移動確認・安定数・欠測理由だけを非公開で集計する。欠落・破棄や
時刻不明は評価不能。画像の追加保存、別試行からの補完、時刻推定は行わない。
受動では集計結果から収集候補や次操作の権限を与えない。
