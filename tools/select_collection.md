# 選曲画像の収集（Draft PR #75）

[Windowsでの試験とPowerShellコマンド](../engineering/runbooks/select-collection-test.md)。
校正の JSON と参照 PNG を一緒に保管する。通常のアプリ、Portal 送信、DB 登録は起動しない。
試験中はゲームを監視し、異常時は F9。キー送信中の失焦競合を完全には防げない。

|モード|操作|
|---|---|
|Manual|キー送信なし。通常は3取得以上かつ600 msの安定を確認。単発は -Once、重複でも保存する単発は -ForceOnce。|
|Down|任意枠から↓だけで進む。次曲の枠は画面で読む。|
|All|現在枠を保存し、近い端（同距離ならNOV）から反対端まで進む。第4枠なしはEXHまで。|
|ReviewNew|収集後の固定コピーで提案とレビュー。|

- 自動は Spout の新規通知が必要。送信元は既定で Spout_OBS_Filter。-Sender、-Rotate、-FlipY、-Region X,Y,W,H で調整する。左右が逆の環境のみ All に -Reverse を指定する。
- Manual は -Screen や -InputFile も利用可能。手動紐付け用の -Once -CaptureOnly は Spout 専用。READY 後にゲーム前面で F8 を押して離す。独立した画質・静止確認を行い capture-only 以下に保存する。
- Down / All は READY 後、前面の sv6c.exe で F8 を0.5秒程度押して離す。開始確認前に離して READY に戻った場合は改めて押す。開始曲を含む -Count は1～10,000曲、既定2。開始だけはF8解放を画質待ちの起点にする。フォルダまたは指定曲数で終了し、元の枠には戻さない。
- F9、失焦、供給断、世代変更、保存失敗、タイムアウトで停止する。自動再入力、巻き戻し、自動再開は行わない。

## 遷移と保存

入力直前の新規取得を基準に、次のいずれかの変化を検出する。画質待ちと遷移検出は同時に始まる。

|入力|共通|方向固有|
|---|---|---|
|↓|CLEAR RATE、BEST SCORE、EX SCORE、ランプ|ジャケット内側、BPM、レベル数字|
|左右|同上|選択枠|

- 比較座標と暫定値は select_collection_transition.py。平均ハッシュは左の (110,258)～(430,544) を使い、距離6以上で変化。数字・ランプはRGBのいずれかが48以上違う画素が16個以上。DB用ハッシュは変更しない。
- ↓後に選曲UI上で選択枠がなく、4枠の数字内部が全て空欄なら先に正常終了する。空欄の各チャンネル上限80も暫定。部分欠けや読取失敗は未確定。校正不足は開始しない。
- 最初は F8 解放、以降は矢印押下から400 ms以降の新規取得で、必要な遷移、選択枠とレベルを確認して画質を調べる。スコアが先に変わっても左右の移動先が選択されるまで保存しない。取得時刻は単調時計。1000 ms以内に確定できなければ停止する。保存後は次の入力直前に新規取得で位置を再確認する（取得上限350 ms）。同じ曲の収集済み枠は移動を確認し、そのフレームから次の操作へ進む。
- 右小ジャケットは入力前の選択行と移動後の1行上・2行上を比較。2行上だけ一致すれば possible_double。双方一致・双方不一致は unknown。判定による追加待機や停止はない。
- ↓では保存候補にも入力直前との差が必要。最初に変化した項目と保存時の項目は異なってよい。一時変化が消えた場合は元の期限内で次の新規取得を待つ。フォルダ判定が優先される。
- Down / All の保存候補だけ、384×384のジャケット内側 (32,33)～(352,319) の輝度差分の周期成分を確認する。BEST帯と外枠を評価から除き、保存範囲は変えない。横 sx と縦 sy がどちらも0.15以上なら同じ枠で次の新規取得を待つ。起点から900 ms以降の最初の有効候補も低画質なら採用し、新規保存時に WARN を記録して走査を続ける。古い候補の流用、キー再送、1000 msの期限延長はしない。
- CAPTURE の quality_skipped はその譜面で見送った枚数。SUMMARY と進捗 JSON の metrics は quality_retries（待ち直した譜面数）、quality_skipped_frames（見送り総枚数）、low_quality_accepted（今回新規保存した低画質の件数）を記録する。既存撮影は移行不要。
- 終了時の LOW_QUALITY は今回の新規保存分のみ。collection-progress.json の low_quality_captures は同じ収集先の累積履歴で、重複や未確定の撮影を追加しない。[一覧と手動再収集](../engineering/runbooks/select-collection-test.md#低画質保存一覧と手動再収集)を参照。
- 自動の meta.json は schema 1、stability=input_wait。source の quality_origin、quality_ms、elapsed_ms は起点、設定値、実際の取得までの時間。旧 live_stable のフレーム数や安定時間は新方式に付けない。両方式とも以下の再撮影照合対象。静止画像は完全一致のみ。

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

Linux の .venv-agent で実行する。実キー・実機試験を含まない。

```bash
.venv-agent/bin/python -B -m unittest discover -s tests -p 'test_select_collection*.py'
.venv-agent/bin/python -B -m unittest discover -s tests
.venv-agent/bin/python -B -m unittest discover -s misc
.venv-agent/bin/python -B -m tools.select_collection --mode all --count 3 --simulate
```
