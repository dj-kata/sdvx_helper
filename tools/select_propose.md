# 選曲ジャケットの仮提案（PR 4 / #61）

これは撮影済み画像を**オフラインで比較する未承認の補助ツール**です。登録ツール、
決定・承認ファイル、アプリの legacy / shadow / hybrid、API・OBS・スコア保存とは接続しません。
候補が正しそうでも、人が確認するまで譜面登録に使用しないでください。通常起動の[承認済み照合](select_hybrid.md)とは独立です。

## 実行方法（Windows PowerShell）

リポジトリ直下で行います。従来どおり `.env` の WUV は Windows 版 uv です。既存の `.venv`
は作り直さず、一時環境を使用します。Python 3.12、固定依存の Pillow・NumPy が必要です。
GUI/OBS/外部APIへの接続は不要です。初回に依存を取得する場合を除きネット接続は不要です。

```powershell
$uv = ((Get-Content .env | Where-Object { $_ -match '^WUV=' }) -split '=',2)[1].Trim().Trim('"').Trim("'")
function Invoke-ProposePython {
  & $uv run --isolated --locked --python 3.12 python @args
  if ($LASTEXITCODE) { throw "proposal failed" }
}
$d = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
Invoke-ProposePython -m tools.demo_select_propose $d
Invoke-ProposePython -m tools.select_propose "$d/captures" "$d/proposals" --calibration "$d/calibration.json" --synthetic-master "$d/master.json"
Invoke-Item "$d/proposals/proposals.html"
```

デモは合成パターンのみで、実登録には流用しません。通常の収集データでは `--synthetic-master`
を指定しません。リポジトリに含まれる信頼済みマスタ `resources/musiclistv3.sdvxh` を読み、
実際に読んだバイト列のSHA-256で版を識別します。任意のpickleを外部から入力する機能はありません。

```powershell
$root = '..\captures'
$out = '..\proposals-01'   # 存在しないディレクトリ（親は作成済み）
$cal = '..\private-calibration\calibration.json'
Invoke-ProposePython -m tools.select_propose $root $out --calibration $cal
Invoke-Item "$out/proposals.html"
```

登録済みの検証済み addon を照合する場合のみ、追加で `--addon '..\review\addon.json' --condition jp`
のように指定します。条件名は既存addonのconditionと合わせてください。条件未指定で既知の例外に
近い場合は保守的に照合します。addon未指定の場合は例外未照合であり、通常画像の保証ではありません。
マスタ版不一致、不正なaddon、重複JSONキー、競合例外は開始時に停止します。
収集元や登録作業先と異なる新しい出力先を指定します。リンク/ジャンクション・UNC経由や入出力の重なりは拒否します。ローカルディスク上で実行し、実行中は入力・出力先を他の操作で変更しないでください。
再実行時は新しい出力先（例 `proposals-02`）を使います。旧結果は変更しません。失敗時の出力を今回の
成功結果と取り違えないよう、終了コードと新しい出力先を確認してください。

## 私用校正

撮影済みの5枚のPNGを使います。寸法・領域は既存収集形式に固定され、リサイズや正解曲からの補完を行いません。

| ファイル | 寸法 | 観測 |
|---|---:|---|
| jacket.png | 384×384 | 旧ROI (16,17,368,369) の8×8、新ROI (59,36,339,316) の16×16 |
| levels.png | 488×112 | 4枠の選択タブと2桁レベル |
| difficulty.png | 84×72 | 選択行の補助照合 |
| title.png | 384×68 | 左曲名とアーティスト |
| title_right.png | 408×42 | 右曲名 |

`calibration.json` のあるフォルダー以下に、自分で確認した参考PNGを置きます。
0〜9それぞれの実際の数字を、枠（nov/adv/exh/APPEND）と桁（tens/ones）で指定してください。
複数画像を参照できます。以下は形式だけの例です（実際の見本に置換し、全10数字を揃える必要があります）。

```json
{
  "digits": {
    "0": [{"image": "reference/a/levels.png", "slot": "nov", "position": "tens"}],
    "1": [{"image": "reference/b/levels.png", "slot": "exh", "position": "tens"}]
  },
  "right": [
    {"image": "reference/a/difficulty.png", "slot": "nov", "level": 5},
    {"image": "reference/b/difficulty.png", "slot": "exh", "level": 18}
  ]
}
```

左タブは x=44,158,273,387、幅62の y=4..15（両端含む）でRGB総和を比較します。
数字は x=47,162,276,391 から27pxずつ2桁、y=20..69（両端含む）、最小RGBの
`clip((min(R,G,B)-155)/85,0,1)` とテンプレートの平均二乗誤差を、左右±1pxの
ゼロパディングずれ込みで比較します。最小誤差と次点差の暫定閾値を記録します。
全10数字がないと視認できる数字を未校正と判定します。空欄、欠損、曖昧、先頭0は別扱いです。
右側のJSON形式は変更せず、同じ `slot` / `level` に複数見本（第4枠の表示違いを含む）を指定できます。
`difficulty.png` 内の数値 (15,6,67,49) と難易度名 (4,50,80,64) を独立に切り出し（右下端非包含）、
左数字と同じ白色成分の変換 `clip((min(R,G,B)-155)/85,0,1)` を適用します。
背景色を含む全体RGB誤差は使いません。各領域で異なるレベル／枠の見本を2ラベル以上必要とし、
同ラベル内の最小MSEを比較します。同ラベルの複数見本は次点になりません。
暫定条件は難易度名MSE≤0.015、レベル数値MSE≤0.010、両領域の次点差≥0.006、ピーク・空間コントラスト≥0.20、
平均白色成分は難易度名≥0.008・レベル数値≥0.04、白色成分>0.05の画素率<0.95です。
極端に薄い/小さい/劣化した数字は、入力・見本とも未照合にします。
数値はさらに、同じ最良見本との白色成分の相対誤差
`sum((a-b)^2) / sum(max(a,b)^2)`（画素ごとの最大値の二乗和で正規化）≤0.04 を要求します。
暗い文字・小さな文字で全ROIのMSEだけが小さくなる誤一致を抑制するための保守的な暫定条件です。
絶対誤差の順位・別ラベル次点差は維持し、未知ラベルの点数を左表示から与えません。
絶対・相対誤差の両条件は同じ見本で評価し、右の位置ずれ探索は行いません。
合成の部分校正比較は `python -m tools.benchmark_select_right_badge` で再実行できます。既知/未登録レベルを分けて集計し、閾値の違いによる保留増加も記録します。実画像の精度保証ではありません。
信頼できる両領域が左表示と一致した場合のみmatch、片方でも信頼できる矛盾があればconflictで
直接提案・推定根拠から除外します。その他はunverified（左やマスタから補完しない）。
低信号の見本は該当領域のみ照合から除外し、旧JSON全体を無効にしません。
`right_check.slot_details` / `level_details` には最良ラベル・次点・MSE・差・見本数・判定理由、
校正identityには各見本の `valid_slot` / `valid_level` を記録します。
見本のない文字形、明るい背景や劣化文字が正しく区別できるかは実画像での再校正・独立評価が必要です。
劣化等で別数字が同じ特徴になる場合は距離だけでは識別できず、部分校正で全ての誤提案を防げる保証はありません。
右欄の未照合を許す提案には `right_check.visual_review_required: true` を出力し、HTMLのグループ見出し・個別行でも「右欄未照合・要目視確認」と表示します。
校正のJSON・参考PNGの識別子、暫定しきい値を結果に持たせます。校正用と独立評価用の撮影は分離してください。

## 判定方針

- 選択枠と実測レベル列で旧8×8を絞り、曲キー単位で順位を付けます。
  実測4枠は完全一致。第4枠が明確な空欄の場合だけ先頭3枠で比較し、DBの第4枠は保持します。
  首位距離9以下、次点あり、差4以上が必要です。全体上位も global_candidates に残し、
  完全一致や4以上優位な別曲、同距離、異曲共用の旧値（shared_legacy_hash）を直接根拠から外します。
- 推定では実測列と左右曲名（輝度 clip(L-90,0,145) のコサイン類似度が各0.96以上）を比較します。
  アーティストも0.96以上が原則です。同じ表示名で区別が必要な候補がなく、
  ジャケット距離16以下のときだけスクロール差を許容します。別枠の直接根拠を枠・画像単位で重複排除します。
  引き継ぐのは曲識別子のみ。各撮影から求めた枠・レベル・16×16を維持します。
- 競合、既知例外、曖昧表示、同じ枠の矛盾は保留します。仮提案を次の推定元にせず、
  同曲らしい未知画像をグループにしても曲名を確定しません。
- 16×16近接距離16は目視確認の目安です。未登録曲・未知の共通画像・似た曲名や長いスクロールを
  完全には区別できません。誤提案件数を減らすため条件を厳しくしており、未提案は正常な結果です。

## 出力

`proposals.json` が機械可読な記録で、スキーマは `select-jacket-proposals-v1`。
`approval: "unapproved"` とし、登録用addon・decisionsには使用できません。
最小概念例（実際はマスタ、校正、設定、候補・根拠・信頼度を含む）：

```json
{
  "schema": "select-jacket-proposals-v1",
  "approval": "unapproved",
  "counts": {"total": 1, "direct": 0, "inferred": 0, "review": 1, "invalid": 0},
  "rows": [{"source": "chart_001", "status": "review", "proposal_key": null,
            "proposal_song": null, "reasons": ["title_unverified"]}]
}
```

`direct` は直接候補、`inferred` は別枠の直接根拠による仮提案、`review` は要確認、
`invalid` は入力・遷移等で無効。review/invalidは最終キーを持ちません。
`source` とPR1互換の `digest` で目視結果と突き合わせます。メタのハッシュは独立しています。
撮影総数と各状態の合計、重複を除く提案譜面数・要確認グループ数は別集計です。
`proposals.html` は閲覧専用、要確認グループを先頭に開いて並べ、通常の仮提案グループは折りたたみます。元画像のローカルリンクを表示し、桁ごとの詳細な信頼度はJSONを参照してください。
ファイルは外部に送らず、原寸画像を埋め込みません。校正・撮影画像・JSON/HTMLは個人データとして
公開リポジトリに登録しないでください。

### 主な理由コード

複数の理由を同時に記録します。理由のない直接・推定も未承認です。

| コード | 意味 |
|---|---|
| `linked_or_unreadable_capture`, `unreadable_png` | リンク・読めない撮影/PNG。digestが不明な撮影は重複計上しない |
| `missing_*`, `invalid_*`, `image_analysis_failed` | 必須PNG欠損、寸法・形式・内容不正、画像判定不能 |
| `transition`, `invalid_meta`, `invalid_meta_flag` | 遷移期間・メタ破損・不明フラグ |
| `flat_jacket`, `jacket_unavailable` | 構造のないジャケット・特徴量なし |
| `slot_tie`, `slot_dark`, `slot_ambiguous`, `slot_unavailable` | 選択枠の同点・暗転・僅差・不明 |
| `digit_calibration_incomplete`, `level_partial`, `level_zero`, `level_uncertain`, `levels_unavailable`, `selected_level_unverified`, `selected_level_blank` | レベルを独立判定できない |
| `right_conflict`, `title_unverified`, `title_unavailable` | 左右表示矛盾またはタイトル情報不足（右欄未照合は right_check に別記） |
| `legacy_no_candidate`, `legacy_distance`, `legacy_no_runner_up`, `legacy_ambiguous`, `legacy_level_mismatch` | 旧8×8候補なし・遠距離・次点なし・僅差/同点・表示とマスタ不一致 |
| `strong_legacy_conflict`, `ambiguous_title_evidence`, `no_eligible_direct_evidence`, `inferred_chart_missing`, `inferred_level_mismatch` | 推定根拠不足、競合、存在しない対象譜面/レベル不一致 |
| `known_exception`, `addon_near_other_song`, `addon_same_key_conflict` | 既知例外、addon内の異曲近接・同一キー異値 |
| `title_song_conflict`, `same_slot_conflict`, `batch_same_key_conflict`, `batch_near_other_song` | 撮影間の曲候補・枠・画像の矛盾 |

## 回帰・独立評価

合成デモから得た正解ラベルを通常CLIに渡さないでください。テスト用の
`tools.select_propose.calculate(..., exclude_songs=(曲キー,))` は指定曲の旧8×8を全枠で
検索対象外にする負例評価用の入口です。通常CLIはこの引数を公開しません。
マスタに存在しない譜面と旧値の未登録を別扱いとし、同じ標本を校正に使った結果を独立評価としません。

既存登録ツールのPillowだけでの利用は[従来の手順](select_register.md)のままです。
全回帰はプロジェクトの固定依存環境で `python -B -m unittest discover -s tests`。
PR 5の編集・承認、PR 6の収集自動化は含みません。

### 規模試験の再現（合成データのみ）

次はCIとは独立したローカル計測です。最初の2つは特徴量からの照合、最後は7種類の
合成画像を9000撮影として繰り返すPNG読込・判定・出力込みの測定です。入力生成時間を区別し、
ピークRSSはプロセス全体、出力サイズは生成したJSON/HTML（特徴量測定では行のJSON）を示します。
同じPCで他の高負荷処理を止め、BLASスレッド数を固定してください。

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
Invoke-ProposePython -m tools.benchmark_select_propose --count 9000 --scenario spread
Invoke-ProposePython -m tools.benchmark_select_propose --count 9000 --scenario concentrated
Invoke-ProposePython -m tools.benchmark_select_propose --ambiguity
$env:OPENBLAS_NUM_THREADS = '2'
Invoke-ProposePython -m tools.benchmark_select_propose --count 9000 --png-inclusive
```

負例の `--ambiguity` は、正解曲の旧値を全枠から除外すると、別曲の近い旧値と全レベルが一致して
誤った直接根拠が成立し、他枠にも誤提案が及び得ることを測る意図的な識別不能例です。
これを正答率に混ぜたり、閾値を緩めて補正したりしません。仮提案は必ず人が確認してください。

`--ambiguity` は距離のみ（同点保留）、次点差追加、4レベル照合追加、最終提案の
正答/誤提案/保留を別々に出力します。独立した確認表がある場合も、候補生成後に
`tools.benchmark_select_propose.stage_counts(result["rows"], master, labels)`
で同じ比較ができます。labelsは相対sourceをキーとする辞書です。
譜面単位の評価例：
```python
from tools.benchmark_select_propose import stage_counts

labels = {"chart_example": {"digest": "撮影digest（64桁のSHA-256）",
                            "song": "正解曲キー",
                            "key": "独立確認した正解譜面キー（64桁）"}}
counts = stage_counts(result["rows"], master, labels)
```
`key` はマスタの譜面カタログのキー（曲キー＋novice/advanced/exhaust/maximumのSHA-256）。
距離・差・レベルの各段階は条件を満たした首位候補のkey、最終段階はproposal_keyを比較し、
同曲別枠も誤提案、提案なしは保留とします。keyを持たない旧ラベルは従来通り**曲単位**であり、
難易度の取り違えは検出しません。両形式が混在する場合、曲と譜面キーが矛盾する場合、
digest不一致、未知キーの場合は停止します。合成ベンチマークも譜面単位で集計します。
正解ラベルは候補生成後の評価だけで使用し、私用結果とともにローカルで扱い、提出ファイルには含めません。

### 撮影のみ素材の仮提案

PR #75 の `capture-only/capture_*` は専用形式として厳格に読み、通常の
`chart_*` と区別します。5画像の観測レベル/選択枠と取得証拠を照合し、曲名の
根拠が不足していても有効な素材は `review` の個別紐付け専用のまま残します。
旧8×8候補・距離は検索補助のみで、direct/inferred・推定元にはしません。
未対応形式、欠損、不正な証拠、枠・数字の食い違いは無効となります。
仮のmetaフラグの追加では専用形式になりません。
専用素材を含む固定集合の確認手順は [PR5確認](select_review.md) を参照してください。
