# Pack Collector 梱包手順（依頼者専用・Windows x64）

通常アプリ用 ZIP とは別物。Portal の設定も配布元の DB も不要。成果物に実際の校正は付かず、そのままでは入力前に停止する。OBS + Spout_OBS_Filter が必要。協力者には梱包後の ZIP と同梱の [1枚手順](pack_guide.txt) だけを渡す。

## 公開 CI：未校正のベース

1. レビュー済みのコミットを確認する。Actions → **Pack Collector (Windows)** → **Run workflow** で対象 ref を固定して実行（手動起動は定義が既定ブランチに入ってから）。PR では変更パスに応じた自動試験。PR の SHA は仮想マージ版で、配布には正式に確認したビルドを使う。
2. 成功した実行のログで `Collector source:` が対象 SHA と一致することと、最後の `SHA-256:`（内側の ZIP）を確認。Artifact `pack-collector-base-<SHA>`（7日）をダウンロードし、外側だけを展開。内部は `PackCollector-base.zip`、その `.sha256`、`pack_guide.txt`。CI は日本語・空白を含む別パスへ展開して凍結版の模擬収集、校正欠落時の停止と合成校正の検査を行う。合成校正は ZIP には戻さない。
3. 通常リリース、Portal への接続・秘密情報、実際の入力や画面は使用しない。CI 成功は実機での収集成功を保証しない。

## 非公開・ローカル梱包

実データで確認済みの right-v2 相当の校正 JSON と、そこから相対参照する PNG を元の階層で用意。左欄 0〜9、右欄 nov/adv/exh/APPEND の各枠に有効な枠名・レベルの参照が必要。全レベルの網羅やラベルの正解は判定できない。JSON の SHA と実測に使用した参照一式を照合し、参照画像が再配布可能であること、個人情報を含まないことを目視でも確認する。権利不明なら配布しない。校正や成果物はリポジトリ外に置き Git・CI に渡さない。

信頼済みの同一コミットを Windows でチェックアウトし、ルートで Windows 版 uv を使用する。例のパス・ハッシュは置換する。

```powershell
uv run --isolated --locked --no-env-file --python 3.12 python -m tools.build_pack_release "D:\作業\PackCollector-base.zip" "D:\非公開\right-v2.json" "D:\作業\PackCollector-ready.zip" --sha256 "<ログのベースZIPの64桁SHA-256>" --allow-redistribution
if ($LASTEXITCODE -ne 0) { throw "梱包失敗。配布しないこと" }
Get-FileHash "D:\作業\PackCollector-ready.zip" -Algorithm SHA256
```

- ハッシュを確認したベース内の exe を実行するので、不明な ZIP、無関係な PR 成果物や未確認版は使わない。依存取得後の処理はローカルのみ。新しい ZIP 名を使う。
- 検証済みのラベルと RGB 画素のみで `PackCollector/calibration/right.json` と `refs/<SHA256>.png` を再構築する。写真の画素そのものは残る。元ファイル名や PNG メタデータは引き継がない。参照画素の一致・生成後の識別子（Profile ID）を確認し、提出物との照合用に梱包版の校正も依頼者が保管する。
- 生成 ZIP を展開した exe の `--check-calibration` が成功した場合だけ出力する。最終 SHA-256 を隣の `.sha256` と照合し、別フォルダで既知パックの実機試験を行う。曲数、全枠、フォルダ停止、画質、F9・フォーカス喪失、提出 ZIP の再読込を照合後、許可された協力者 1 名でまず小規模に試験。公開リリースはしない。

## 入力方式・検証範囲

- 自動は基準 9a7836f の All がベース。新規フレーム通知・取得順・同一送信元世代・前面の sv6c.exe・F8解放を確認する。別画面や黒画面と判断した場合は停止。F9・前面喪失は画像処理中も別スレッドで監視するが、瞬間的な切替や OS 入力送信との競合は完全には防げない。送信元名だけで映像とゲームの同一性は証明できない。OBS でゲーム単体の映像を確認してから操作する。
- OBS なしの候補は [Windows Graphics Capture の HWND 指定](https://learn.microsoft.com/en-us/windows/win32/api/windows.graphics.capture.interop/nf-windows-graphics-capture-interop-igraphicscaptureiteminterop-createforwindow)。静止画の反復取得だけでは新規フレームを保証できない。実機でウィンドウ再生成、単調なフレーム時刻、DPI、回転、黒画面・凍結・遮蔽、F9・前面喪失を送信なしで評価するまで不採用。デスクトップ取得への切替なし。
- All は400 ms以降に評価し、低画質の場合は900 msまで待つ。上限は既存の10,000曲。境界、上限、手動停止を区別する。入力前の level2 / lamp 変化判定もそのまま。既知の誤停止を含めて実機確認し、停止を回避するために確認を省略しない。
- 通常のスコア・ランプ領域は提出範囲外。ジャケット内の BEST 表示は原画像の一部で保持。切り抜き内の重ね表示は自動除去できない。名前・成績・通知等の映り込みがあれば送らない。手渡しのみで、提出 ZIP は暗号化も署名もされていない。

## 受領（ソースのルート、Windows 版 uv）

展開先・提案先はリポジトリ外の既存フォルダ配下で、それぞれ未使用の名前を指定する。提出 ZIP は自分で直接展開せず、次の検査を通す。手元の梱包版 right.json の SHA-256 と manifest.json の calibration、版情報と commit を照合する。

```powershell
uv run --isolated --locked --no-env-file --python 3.12 python -m tools.pack_archive "D:\受領\pack-例.zip" "D:\受領\確認01"
if ($LASTEXITCODE -ne 0) { throw "受領検証失敗" }
# 内容・対象パック・曲数・欠損・警告を確認してから別途実行
uv run --isolated --locked --no-env-file --python 3.12 python -m tools.select_propose "D:\受領\確認01\captures" "D:\受領\提案01" --calibration "D:\作業\PackCollector\calibration\right.json"
```

manifest の low_quality は撮影順（1始まり）、possible_double_moves は移動先の曲順。partial は全件扱いしない。共通絵、未登録、別パックとの重なり、未購入は曲名画像・枠も使って受領側で確認する。自動承認やマスタへの登録はない。模擬ZIPは通常受領を拒否する。原本は別保管し、転送途中の破損や例外時に再利用できるようにする。

## 切替時の停止・再試験（協力者版のみ）

1. 最初に NOV、次に第4枠から同じ既知曲を試し、すぐ隣の枠に1回だけ移ることを確認。続いて3枠・4枠混在の既知パックを照合。黒画面、前面喪失、F9、送信停止も別試行で確認する。停止中に再送しない。
2. 元の All の取得順・鮮度・skip_before を通過したフレームだけを正規化し UI 判定する。UI 不成立は採用せず、同じ入力からの設定期限内（UI喪失中は従来の1秒が上限）に新しい有効な遷移が得られなければ停止。保存後の再確認窓は従来の350 ms。画質判定開始400 ms・低画質待機900 msも変更しない。READY の連続表示を抑えても、内部の待機条件は変わらない。
3. DOWN 後の一瞬の空欄では終了しない。通常の保存と同じ400 msから、新規の境界画像を3枚以上かつ100 ms以上観測する。短い点滅を避け、通常の20 Hzで3枚分を観測し、残り500 msを余裕とする設計値。間隔150 ms超、別表示、UI不成立で連続証拠を破棄する。境界未確定なら部分扱い。これらは実ゲームのアニメーション長の実測値ではない。境界確認も収録曲数の証明ではない。
4. 曲内の全枠のレベルが食い違うと、その曲の原本を残して停止し、曲単位で除外する。提出対象が0ならZIPなし。手動で位置を確認して別試行にする。通常のF9では確定済みの途中曲も従来どおり保持する。
5. 保存先の diagnostics.txt（UTF-8 BOM付き）はローカル専用。reason・stage・key・elapsed_ms は走査停止、zip・verification は提出物の作成と再読込の成否。field が level2 や lamp なら入力前の選択変化。ui_failures は評価した新規フレームだけを数え、未評価時間の画面状態を推測しない。saved は除外前、included は検証済みZIPの件数。通常提出には含めない。

## R5：保存先と再試験

- 凍結版はカレントディレクトリに依存せず、実行中のexeの親を使用。自動では検証した complete が真なら「提出用」、偽なら「途中停止」。日時は保存時のローカル時刻で、同名の場合は -02 以降を付ける。0件・校正不足時は提出物なし。ソース版は実行ごとのローカル領域のみ。
- 原本・進捗・ログ・diagnostics.txt・検証済み控えは従来の %LOCALAPPDATA% 配下の SDVX-Pack に保持。exe側で作成できなければ控えを再照合し、画面でその場所を案内。通常は「提出用」のみ、代替時も案内された正常ZIPだけを渡す。Dで診断、OでZIPの場所を開く。
- コピーは出力側の非ZIP一時名に書き、同期・ハッシュ照合後、既存名を置換しない操作で確定し、再読込で同一性とSHA-256を確認。リンクやジャンクションを拒否。出力不可時に権限変更しない。異常終了時にexe横に残った .pack- で始まる tmp は提出しない。旧版の結果や既存ZIPは消さない。
- 再試験は旧版から分離した新規フォルダで実施。前回の既知パックをNOVと第4枠開始で各1回。8曲30譜面・境界・警告・受領を比較。作業フォルダが異なるショートカット、ローカル領域と別ドライブ、F9で部分停止、専用の空の試験配置で「提出用」と同名ファイルを置いた代替保存も確認する。診断項目の export と zip は別段階。explorer_open は自動起動要求の結果で、ウィンドウの視認を保証しない。

## R6：取得順序の再試験

操作やOBS設定は変更不要。停止した場合は D＋Enter で原本側の diagnostics.txt を確認します。通常の提出ZIPには含めません。次の診断値だけで切り分けられる場合は原本やスクリーンショットを渡さないでください。

- 自動収集の開始後は、観測した連番と取得時刻の両方が進んだ場合だけ評価します。両方同一はキャッシュ。連番だけ進む場合は観測した連番を更新して待ち、保存・遷移・UI復帰・境界判定・入力の根拠にしません。既存の鮮度、開始1秒・入力ごとの固定期限、保存後350 ms、画質400/900 msは更新・延長しません。
- reason は大分類、reason_detail は固定の詳細コードです。acquisition_sequence_backward / acquisition_timestamp_backward は逆行、acquisition_sequence_time_conflict は同じ連番の時刻変化。previous_sequence / current_sequence / sequence_delta / timestamp_delta_ms は最後の比較値です。equal_timestamp_skipped と equal_timestamp_max_consecutive は同一時刻の別連番を見送った総数・最長連続数（キャッシュ再読は別計数）。これらが正でも、後続の新しい時刻で正常完走すれば異常停止ではありません。
- equal_timestamp_stalled は同時刻継続、frame_stale は鮮度超過、sender_new_missing は新規証拠不足、generation_changed は送信元世代変化、spout_disconnected は切断、frame_size_changed は寸法変化。ui_not_recognized と transition_timeout は画面認識と遷移待ちの区別です。参照するのは評価窓内の観測だけです。
- clock_resolution_ms はPythonの get_clock_info が報告する時計の分解能であり、実際のフレーム間隔やOBSのFPSではありません。Windowsの [CPython 3.12](https://github.com/python/cpython/blob/3.12/Python/pytime.c) では monotonic は [GetTickCount64](https://learn.microsoft.com/en-us/windows/win32/api/sysinfoapi/nf-sysinfoapi-gettickcount64)、perf_counter は QueryPerformanceCounter。受信側だけ時計を変更すると通常アプリやキー時刻との比較が壊れるため、単一の monotonic を維持します。perf_counter_ns は同じ時計内のキー保持時間差にのみ使用します。
- 再試験は元のFPSで、初回F8解放後の最初の保存、左右とDOWN、3/4枠混在、境界、F9部分保存を確認します。停止時は reason_detail と stage、連番・時刻差、キー数、保存数を記録。F8解放直後の経過時間だけから時計やFPSを原因と断定しません。

## R7：入力の調整と局所診断

凍結は既存の cx_Freeze。pack_input.TEMPLATE から生成した UTF-8 BOM 付き PackCollector.ini だけを exe 隣に配置し、未校正・校正済みとも初期バイト列を照合。利用者の作業ディレクトリの設定は同梱しない。実行時は起動時だけ読む。欠落項目は初期値、重複・未知・不正値は入力前停止。[手順](pack_guide.txt)の範囲を守る。リピート開始時間は実機未確定のため100 msは許容せず80 msまで。OSの遅延やゲーム側のリピートを完全には防げない。

通常Allは12 ms・待機なし・1秒のまま。Packは50/0/1500 ms。追加待機後も新たな取得と位置確認が必須。開始は従来の1秒、各遷移はキー押下時点からの固定期限で、再送なし。1秒超の実測値は丸め込まない。受領時はR7のpack_archiveで検査する（旧ツールの上限は1秒）。提出形式・切り抜きは同じ。

diagnostics.txt の press_status / release_status はOS応答、actual_hold_ms は高分解能のAPI完了間隔。ゲーム側の受付を示さない。prior_keys は直前19回（最新は別欄）まで。fresh_frames は遷移評価対象の新規UIフレーム数。same_slot_frames だけなら移動未観測、first_change_field がスコア等なら周辺変化の可能性。expected_slot_frames と classification_failures は枠移動後の読取失敗、unknown_slot_frames は枠不明、quality_rejected_frames は画質待ち。APPENDは第4枠。DOWNは同枠の別曲もあるので枠だけで成否を決めない。

横移動タイムアウト時は前面・新鮮な直近観測・両画像の選曲UIと曲表示・枠・レベルを確認できた場合だけ原本側に levels_before.png / levels_timeout.png（488×112）を保存。失敗しても停止理由は維持。診断、設定、画像は提出しない。実機ではゲーム単体の映像に限定し、目視で選択枠と曲数を照合する。

## R8：方向別設定と観測統計

LEFT/RIGHT は Horizontal、DOWN は Vertical。項目ごとに方向指定→R7共通指定→初期値の順。上書きされる値も検査し、不正なら入力しない。既存INIは変更しない。

diagnostics.txt の observed_new は F8 解放以降に順序・鮮度を通った新規観測、evaluated_ui は待機中のデコード省略やUI不成立を除いた数。observed_fps は収集側の実効値で、処理・保存時間を含み送信側FPSや連番欠落率を表さない。interval_ms は新規取得の間隔。max_no_new_ms は開始・終了端も含む。平均・最大・最小は全体、中央値は直近2048標本（2件以上）、p95は同20件以上のみ。
各方向の requests は送信要求、accepted / released はOS応答。expected_ms は横なら変化判定後の期待枠、DOWNなら変化後に曲として分類できた最初の候補（別曲の保証ではない）。capture_ms は画質待ち後の採用フレーム時刻まで。saved は保存成功数、通過・正常境界は除外。last_fresh_age_ms は待ち切れ時の最終新規フレームの経過時間。ゲーム側の入力受理は推測しない。

## R9：手動操作・自動撮影（別経路）

- 起動時のみ [Collection] Mode = manual を選択。省略時は auto。収集中の自動切替なし。協力者は[手順](pack_guide.txt)を参照。前面のゲームとプロセスを照合し、F8を離した後のSpoutのみ。矢印を禁止する自動用ガードではなく、送信経路自体を呼ばない。F9・前面喪失は監視継続。
- 既存の手動分類・Stableを使用。同じ幾何・枠・レベル一覧、ジャケットと表示、3つの文字領域の安定を新規3フレーム以上・600 ms以上（間隔400 ms以内）確認。低画質時は900 msまで待ち、以降は要確認。タイムスタンプ同値は証拠にせず、順序異常・鮮度異常で停止。選曲UIを1秒失うと停止。選択を保持するだけでは終了しない。
- 曲内は3文字領域と全レベルの整合を要求し、別難易度のジャケット差は許容。各曲はF8の新規押下・解放でのみ開始。WAIT_NEXT中は選曲移動しても撮影しない。F8解放後に新しい安定窓を開始し、全枠撮影済みの前曲と照合する。両曲名の明確な差、または広い共通・移動重なりを除外した文字領域の差を左右両方（またはレベル一覧・アーティストの相違という独立根拠）で確認。同じ曲は再開始せず待機、明確な戻り・境界不確定・未撮影のまま次曲へ移動した場合は統合せず部分停止。画像上区別不能な同名同アーティスト同レベルや通過曲は保証できない。最大256曲。F9を押す前に収録曲数を確認する。
- 新規手動専用 sdvx-pack-manual-v2 は常に complete=false。観測した楽曲の枠が揃った状態でのF9のみ observed_complete=true、提出用/manual-。未確定、未撮影、異常は途中停止/partial-。命名だけで判定しない。診断の manual_missing は最後に識別した曲の不足分。途中の未観測曲数ではない。低画質は個別確認する。
- 同版 pack_archive で検証。自動の sdvx-pack-v1 と区別し、live_stable の stable_ms・stable_frames・manual_song を使用。曲の初回撮影 source.manual_start=F8、後続枠 continuation を必須とし、撮影順、明示境界の画像根拠、曲内の同一性、枠重複、画像・manifestを同じ判定で再検査。旧手動v1も従来の厳格な境界条件で受領可能だが、新v2は旧検証器では受領不可。署名ではないためF8操作・時間や網羅性の真偽までは証明しない。校正照合・未承認提案のコマンドは上記のまま。校正は別梱包。既存の capture_only 資料とは違い通常 chart_* の5画像＋meta.json。
- 実機では本人が既知の3枠/4枠・8曲30譜面を両方向から照合し、音、操作競合なし、前面喪失、F9途中停止、受領・候補生成を確認した後、協力者はまず少数で確認してから本番。端末の音声設定によっては鳴らないため、表示も確認する。

### 依頼者向け：既存の自動収集ZIPを使うオフライン回帰

レビュー対象のチェックアウトでWindows版uvを使います。OBSもゲームも不要です。
ZIPは信頼できるローカルの原本を指定し、処理中は変更しません。

```powershell
$zip = (Read-Host '自動収集した pack- または partial- ZIPの絶対パス').Trim().Trim('"')
& $uv run --isolated --locked --no-env-file --python 3.12 python -B -m tools.pack_replay "$zip"
$normal = $LASTEXITCODE
& $uv run --isolated --locked --no-env-file --python 3.12 python -B -m tools.pack_replay --reverse "$zip"
if ($normal -ne 0 -or $LASTEXITCODE -ne 0) { throw '曲境界またはZIPの確認が必要です' }
```

- 自動ZIPの検証後、各曲の先頭を仮のF8とし、保存順／各曲内の逆順で署名を照合します。
  groups の song・slot は1始まり。evidence と within_song_mismatch（ある場合）を確認します。
  画面が不確定、同曲、過去の曲への戻り、曲内不一致なら roundtrip=false。撮影・配布を止めて再確認します。
- 一時領域に限り、静止画を300 ms間隔の4観測と仮定し、simulated=trueの手動v2を生成・再展開。
  自動の部分ZIPは部分扱いのままです。原本のSHA-256を前後で比較し、提出ZIPを発行しません。
  キー送信・アップロードなし。実際のF8操作、フレームの安定、Spoutの遷移、全曲網羅は証明しません。
  受領時と同じくローカルの一時ディスク容量を確保してください。

### 自動モードの観測時刻（R8-N1）

expected_ms は期待枠を初めて観測した時刻で、ゲーム側の実際の入力遅延ではありません。
左右操作で最初の変化から期待枠の初回観測までに新規画像の解析を省略したときだけ
expected_observation_skipped=true。expected_observation_gap_ms は両観測の時間差です。
方向別 expected_with_skips はそのような expected_ms 標本の数です。未観測・DOWNの別曲判定は混ぜません。
例：10 msにスコアだけ変化し、100 msに枠が変化、400 msで枠を確認して保存した場合は
10 / 400 / 400 ms、解析省略あり・観測間隔390 msです。省略中の変化時刻は推定しません。
