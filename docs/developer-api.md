# 開発者向けローカルAPI v1

sdvx_helper の画面状態、選曲した譜面、プレー状態、保存済みリザルトを同じPCのアプリから購読できます。対戦アプリへ渡すこともできますが、表示モードと対戦の採点ルールは別です。参加者の同期・勝敗判定・サーバー転送は外部アプリの役割です。値は画面の認識結果で、ゲームの公式データではありません。

**S2b検証版:** 固定の試験用校正で、Spoutの独立収録4プレー（通常・EX各2本）を再生検証しました。校正は自動では有効化しません。既定ではライブ値と観測時刻は `null`、有効フラグは `false` です。保存済みリザルトの配信は使えます。WindowsではR12の曲情報引き継ぎと、Spout以外の取得経路が未確認です。

評価者が用意した両モードの校正JSONで検証する場合は、SDVX Helperを起動する端末で環境変数 `SDVX_PLAY_SCORE_CALIBRATION` にそのローカルファイルを指定してからAPIを起動してください。両モードのラベル・座標・数字参照値を実画面で別々に校正します。未指定・不正な設定ではライブ読取をしません。合成画像の成功は実機対応を意味しません。画像比較は `python misc/verify_play_scores.py --images ./samples --expected ./samples/expected.csv --calibration ./samples/calibration.json` で実行できます。

桁別の補正を含む最新版の校正には、Windows統合検証Artifactの `validation-profile.json` を使ってください。固定の[旧R9校正JSON](https://raw.githubusercontent.com/dj-kata/sdvx_helper/83e3bff86191ff52c661f40aa9467c3b15fcc5b5/misc/calibration/s2b-r9.json)をローカルに保存できます（SHA-256: `80d562f9f95e2780debacfdbd43ca5dde967402d0d0b281f834be9d68ced6350`）。通常配布版でも、保存したファイルの絶対パスを環境変数 `SDVX_PLAY_SCORE_CALIBRATION` に指定して起動したときだけ読み取りが有効になります。APIをONにするだけでは無校正のままです。

## 設定と接続

設定画面の「開発者向けAPI」を有効にし、ポート（1〜65535）を指定して保存します。初期状態では無効、既定ポートは8770です。無効化・ポート変更で既存接続が切断されます。ポート競合時はAPIだけ起動せず、別ポートやLANへ自動で切り替わることはありません。

~~~text
ws://127.0.0.1:8770/api/v1?topics=screen,select,play,result
~~~

- 待ち受けはIPv4ループバックのみ。読み取り専用ですが認証はなく、同じPC上のほかのプロセスからも接続可能です。ポート転送による外部公開はしないでください。
- Originヘッダーなしだけを許可します。ブラウザーからの直接接続、文字列の `null`、サイトのOriginは拒否されます。
- `/api/v1` だけを受け付けます。`topics` を省くと全4トピックを購読します。空・重複・未知のトピック、複数の `topics`、未知のクエリキーはデータ送信前に拒否します。
- 接続直後に購読分のスナップショットを取得できます。再取得する場合は `{"type":"request_snapshot"}` を256文字以内のJSONテキストで送り、要求間隔を0.5秒以上あけてください。バイナリ、余分なキー、書込命令などは許可しません。不正な要求の影響はその接続に限られます。
- 既存のOBS接続（既定4444）、OBSテンプレート用WebSocket（8767、6トピック）、スマホ閲覧（8787）は別のサービスです。打鍵カウンタのAPI（8769）とも区別してください。両アプリの既存テンプレート配信やスマホ閲覧が同じポートを使う場合は、従来どおり調整が必要です。

### Pythonで試す

APIを有効にした sdvx_helper を起動し、リポジトリのルートから別の端末で実行します。終了は Ctrl+C です。

~~~powershell
uv run --isolated --locked --python 3.12 python misc/developer_api_client.py --port 8770 --topics play result
~~~

`--topics` を省略すると全4種。`--request-snapshot` を付けると接続時に再要求を1回送ります。接続・再接続の際にゲームを起動していなくても、初期状態を受信できます。

## 共通フィールド

メッセージはUTF-8のJSONテキストです。

| フィールド | 型・意味 |
| --- | --- |
| `version` | 整数 `1`。 |
| `type` | `screen`、`select`、`play`、`result` のいずれか。 |
| `session_id` | 起動・API再起動で変わる不透明な文字列。 |
| `play_id` | 現セッション内のプレーを指す文字列。認識できた同曲リトライでも別ID。対応不明・対象外なら `null`。 |
| `sequence` | セッション内、トピックごとに増える正の整数。 |
| `timestamp_ms` | 発行時刻（Unixミリ秒）。再送時は元の連番と時刻を保持。 |
| `data` | トピック固有のオブジェクト。 |

play の sequence には欠番があり得ます。新しいフレームで同じスコアを読めた場合は、新しい番号でスナップショットに反映しますが、追加の一斉配信はしません。最後の購読が切れた後、古い観測を無効にした状態には新しい番号を割り当て、同じ状態の再送は同じ番号を使います。

### `screen` と `select`

~~~json
{"version":1,"type":"screen","session_id":"s-demo","play_id":null,"sequence":4,"timestamp_ms":1797800379000,"data":{"mode":"detect","capture_ready":true,"score_display":null}}
~~~

~~~json
{"version":1,"type":"select","session_id":"s-demo","play_id":null,"sequence":5,"timestamp_ms":1797800379500,"data":{"music":{"title":"サンプル曲","difficulty":"EXH","level":16,"source":"detect"}}}
~~~

`mode` は `init`（画面未判定）、`select`、`detect`（曲決定後の情報画面）、`play`、`result`。取得できない場合は `capture_ready=false` です。通常・EXリザルトは同じ `result` 画面として扱い、`score_display` で `score`、`ex_score`、不明・対象外の `null` を区別します。

`music` の `title` は曲名、`difficulty` は `NOV / ADV / EXH / MXM`。MXMは第4枠の総称で、元の譜面種別は推測しません。`level` は整数または不明の `null`、`source` は `select / detect / result / fallback` のいずれかです。曲名または難易度が特定できなければ `music=null`。選曲・曲決定の読取失敗や画面離脱時は、前曲を返し続けません。照合には曲名・難易度・レベルを使い、曲名と難易度だけのIDで一意とは仮定しません。

曲決定の難易度バッジが既存テンプレート（NOV、ADV、EXH）に一致しない場合、ローカルAPIは `music=null` を返します。未照合の第4枠も含め、MXMに推定したり直前の選曲で上書きしたりしません。通常のアプリ表示とリザルト保存の認識処理は別です。

画面離脱時に公開の `select.music` は消えます。プレー開始につなぐ候補だけは、取得が継続している間、曲決定（`detect`）なら8秒未満、通常の選曲なら2秒未満保持します。取得が2秒以上途切れたり、取得入力を変更したりすると、前の譜面候補やプレーIDは引き継ぎません。表示設定だけの変更は同じプレーを維持します。

### `play`

ライブ値は画像認識結果です。一時的に欠測になることがあります。単発の高い誤読の後は、十分な増加傾向を再確認してから値を再開するため、例外的に直前の公開値より低い値へ訂正されます。勝敗や記録の確定には `result` を使ってください。

~~~json
{"version":1,"type":"play","session_id":"s-demo","play_id":"s-demo-3","sequence":1,"timestamp_ms":1797800380000,"data":{"active":true,"music":{"title":"サンプル曲","difficulty":"EXH","level":16,"source":"detect"},"score_display":null,"score":null,"ex_score":null,"score_valid":false,"ex_score_valid":false,"valid":false,"observed_at_ms":null}}
~~~

`active` はプレー中かどうかです。開始・終了・状態変化を通知し、プレー中は約2秒ごとに生存通知を行います。`music` は暫定譜面。確定結果を受信したらそちらを優先します。

終了付近で取得が途切れず、未判定画面からプレー画面へ2秒以上経って戻った場合は、別プレーと断定できないため新しいIDの発行を保留します。このとき画面の `mode=play` と `play.active=false` が一時的に並存します。元の終了から10秒以内にリザルトへ入れば元のIDに結び付けます。新たな選曲・曲決定、取得元変更、2秒以上の取得断では従来どおり別のIDを発行します。連続取得が確認できない場合はこの保留を行いません。画面だけでは区別できないリトライは10秒の元の期限を超えるまで保留されることがあります。ライブスコアを購読中に以前の有効値がある場合、2秒未満の復帰でも同じ値を再配信せず、増加が確認できてから元のプレーとして復帰します。以前の正の値から0に戻り、その後2回連続で増加する新しい観測が得られた場合は別プレーとして認識します。 復帰には同じスコア欄で過去値との比較が可能で、増加が実際に受理される必要があります。別の欄の据え置き値で却下された急増を補うことはありません。

曲決定画面のAPI向け再試行は、従来の保存用曲名・譜面候補、OBS表示、通知を変更しません。APIが無効な場合は従来どおり初回の読み取りだけです。10秒の期限は最初の離脱時刻を基準とし、一時復帰で延長しません。期限を超えたリザルトは、保存に成功しても play_id=null で確定を通知します。

急増として保留した値は、同じ値や小幅な上下が続いても時間経過だけでは有効になりません。急増に該当しない誤読は一時的に配信されることがあり、通常・EXとも確定には保存済みリザルトを使ってください。

ライブ値が利用可能な実装では、通常スコアは `active && score_valid`、EXスコアは `active && ex_score_valid` のときのみ表示できます。`valid` は両方有効な場合にのみ `true`。`score_display` は画面で大きい値であり、`score`（通常）と `ex_score`（EX）の意味は変わりません。いずれも整数で、正しく読んだゼロと未知の `null` を区別してください。`observed_at_ms` は有効な観測の取得時刻（Unixミリ秒）であり、再送・生存通知では更新されません。

通常スコアが表示されないEX画面では、校正JSONの `modes.ex_score.score` を明示的に `null` にします。その欄は読まず、桁エラーにも数えません。右側のMAX差分、下段の最大CHAIN、前回値や推定値では補いません。EXの領域は必須です。通常表示の副スコア欄は別の実画像で確認してください。両欄を定義した従来の検証用JSONは引き続き使えます。

EX表示でゼロが読めた場合の `data` の抜粋です。EXのみ有効なので `valid` は偽ですが、`active && ex_score_valid` と観測時刻で表示できます。EXも読めない場合は `ex_score` と `observed_at_ms` が `null`、各有効フラグが偽になります。表示モードも不明なら `score_display` は `null` です。確定リザルトは従来どおり保存に成功した値を使います。

```json
{"active":true,"score_display":"ex_score","score":null,"score_valid":false,"ex_score":0,"ex_score_valid":true,"valid":false,"observed_at_ms":1797800380100}
```

### `result`

~~~json
{"version":1,"type":"result","session_id":"s-demo","play_id":"s-demo-3","sequence":8,"timestamp_ms":1797800400123,"data":{"status":"confirmed","music":{"title":"サンプル曲","difficulty":"EXH","level":16,"source":"result"},"score":9876543,"ex_score":5432,"lamp":"clear","grade":"AAA+","score_display":"ex_score","previous":{"score":9800000,"ex_score":null,"lamp":"played"},"updated":true,"chart_changed":false,"confirmation_sequence":8}}
~~~

- `status`: `inactive`（画面外）、`pending`（認識・保存待ち）、`confirmed`（リザルト由来の行をDBにコミット）、`unavailable`（確認可能な保存結果なし）。確定以外の結果フィールドは `null` です。
- `score` と `ex_score` は保存した通常・EXの整数または `null`。互いに換算できません。`lamp` はSDVXのランプ識別子、`grade` は既存の計算値。`previous` は保存前の自己ベスト（未知なら `null`）、`updated` は既存の更新判定です。暫定と保存済みの譜面が照合できる場合のみ `chart_changed` は真偽値になります。
- 通常とEXの表示切替だけでは別結果を作りません。曲未確定、保存失敗・重複却下、選曲登録、F6/F7、CSVや過去画像の取込、画像キャッシュ・画像保存だけでは新規確定を出しません。ゲームのリザルト由来の行が保存されて初めて確定します。
- `confirmation_sequence` は最初に確定したときの連番（整数）で、同じ結果が再表示されても変わりません。スナップショットが返す結果は現在の画面に対応する状態で、過去ログではありません。

## 再接続、失効、確定値への切替

- セッションが変わったら旧表示と連番を破棄します。トピックごとに連番で重複や逆行を除外し、トピック間の着順を仮定しません。再接続のスナップショットは、同じ連番でも表示の復元に使えます。
- 確定数の重複排除キーは `(session_id, data.confirmation_sequence)` です。再送や再表示を新しい確定として数えません。暫定値を置き換えるのは、**同セッション・同一の非nullのプレーID** の確定結果だけです。`play_id=null` の結果や、遅れて届いた別プレーの確定を今のプレーに結び付けないでください。
- 無効、終了、取得断、切断、または最後の有効な観測から5秒でライブ表示を消します。観測時刻の同じ生存通知で延命しません。クライアントは同じPCの観測時刻から残り時間を計算し、経過時間を単調時計で扱います。対戦相手と時計同期しているとは仮定しません。
- 遅い接続は中間値が集約され、または切断されます。再接続して最新状態を取得してください。切断中の全イベント再生や厳密な一度限りの配信は保証しません。
- プレイヤー名、DB行ID、ライバル、トークン、接続設定、ファイルパス、画像・ジャケット、Webhook URLは配信しません。HTTP版、日別集計、対戦サーバーへの接続や書き込みも対象外です。

検証ツールはOCR直後と、CSVの `play_id`・`elapsed_ms` に従って再生した配信相当の値を別々に集計します。両方の集計で、各表示モードにつき全項目が一致し主スコアが非null（0を含む）のフレームが1件以上あり、誤答と入力エラーがないことが最低条件です。欠測は正答率の母数に含めます。この条件の達成だけでは採用せず、通常・EXを校正に使っていない別プレーで独立に評価してください。
