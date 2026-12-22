# Windows: SDVX 統合検証

検証版の起動時に更新確認が出たら、**更新を辞退**してください。更新すると統合ブランチと異なる版を検証することになります。

普段のHelperを閉じ、PowerShellで既存のソースとは別の作業ディレクトリを用意します。初回は:

```powershell
git fetch origin test/sdvx-integration
git worktree add --track -b test/sdvx-integration ..\sdvx_helper-integration origin/test/sdvx-integration
Set-Location ..\sdvx_helper-integration
.\misc\Invoke-SdvxValidation.ps1
```

次回からは検証ワークツリーで:

```powershell
git pull --ff-only
.\misc\Invoke-SdvxValidation.ps1
```

Windows 版 uv が必要です。PATHにない場合は `-Uv C:\...\uv.exe` を指定するか、
検証ソースの `.env` の `WUV` にパスだけを記入します。現在のコミットから、毎回
別のフォルダ（既定は `%LOCALAPPDATA%\SDVX-Helper-Validation` の配下）で最初から
ビルドします。未コミットファイル、`.env`、普段の設定やDB、以前の検証ログはコピーしません。
ビルドだけなら `-BuildOnly`、保存場所を変える場合は `-OutputRoot`（作業ツリー外）を指定します。

既定で Spout（`-SpoutSender Spout_OBS_Filter`）、検証APIポート18770を使います。
名前やポートが異なる場合は `-SpoutSender`・`-Port` を指定してください。
直接取得とOBSは `-CaptureMethod direct_window`・`-CaptureMethod obs_websocket` で
別々に検証できます。OBSの接続先などは起動後に**検証用Helperの設定**から設定します。
普段の設定・DBを検証先と共有しないでください。楽曲データを別途必要とする構成では、
権限のある楽曲リソースだけを、検証exe側の `resources` にローカルでコピーします。

`Connected. Start at song selection.` と表示されてから選曲し、通常・EXを1プレーずつ、
確定リザルトまで進めます。最後に受信側で Ctrl+C を押し、検証版Helperを閉じます。
`api-events.jsonl` に `screen/select/play/result` の全受信、`r12-summary.json` に
プレーごとの判定を保存します。どちらも新規作成専用で上書きしません。曲名・スコア・
時刻などを含むため、受信ログ、設定、DB、画像はGitHubに登録しないでください。

- **PASS**: 購読後の曲決定で観測した最後の `source=detect` と、同じプレーの最初の
  `active=true` で曲名・難易度・レベル・情報源が一致。
- **FAIL**: 観測した有効な曲決定に対して、プレー開始の曲情報が不一致またはnull。
- **INCONCLUSIVE**: 有効な曲決定が見えなかった、すでにプレー中に購読した、取得断・
  保持期限外など。先に選曲画面に戻ってから試し、必要に応じてアプリ側の
  `detect` 読み取りログと照合してください。取得元の世代番号はAPIに含まれません。
  自動判定が不一致の際は、取得元切り替えの有無も確認してください。

全体判定には既定で最低2プレー（`-ExpectedPlays` で変更）が必要です。
曲情報の引き継ぎと、曲名がnullでも判定できるプレーIDの連続性を別々に自動判定します。
`play_identity` は、有効スコアを受信したIDが確定前に空の新IDへ分裂するケースや、
同じIDの異なる確定連番を失敗とします。未確定・起動時の無関係なリザルト・取得断などは
合格に数えません。通常・EXのスコア、ローカルDBの保存・確定結果、
再購読後の表示は併せて確認してください。対象は検証用exeで、正式配布や自動更新の
対象にはしません。

検証版・CI Artifactは `s2b-r26.json` を `validation-profile.json` として同梱します。
従来の `s2b-r9.json` も、旧プロファイルでの再現用に変更せず保持しています。
R26適用後のプロファイルで既存の素材を再生する場合は、
`replay_s2b_calibration` の `--calibration misc/calibration/s2b-r26.json` を指定します。

## Spout 通常表示の診断（R26・R27）

検証用ワークツリーを更新し、普段のHelperを閉じて次を実行します。
Spout名が既定と違う場合は、同じコマンドに `-SpoutSender '実際の名前'` を追加します。

```powershell
.\misc\Invoke-SdvxValidation.ps1 -DiagnoseNormalExh
```

`Connected` が出たら、**通常スコア表示で EXH を1曲**プレーし、確定まで
リザルトを表示したままにします。確定後、検証用Helperだけを閉じて診断ZIPを
まとめます。確定が来ない場合も、受信側で Ctrl+C を押すとそこまでの記録を残します。

- `live-score.jsonl` と `live-hud/`: 処理したフレームの識別子、校正ハッシュ、
  生OCR、時系列判定、配信直前の連番と、件数制限付き・可逆な補正済みHUD。
- `chart-detect/`: 曲決定時に認識した難易度の候補と、難易度・レベルの切り抜き。
- `api-events.jsonl` と `r12-summary.json`: 実際の受信イベントと判定。
  配信と受信は `session_id`・`type`・`sequence` で照合できます。
  スナップショット専用の更新は、その連番が受信ログになくても異常ではありません。
  detect→play の転送判定と、EXH・確定譜面との照合は別々です。

PowerShellに表示される `spout-normal-exh-diagnostics.zip` はローカル保存のみです。
曲名・スコア・時刻が含まれるため、共有する場合は中身を確認し、非公開で渡してください。
通常の設定・DB・全画面画像はこのZIPに含めません。

## 全取得方式向けの診断（曲決定・リザルト・プレーID）

各取得方式で一曲ずつ、疑わしい条件を再現する場合に使います。通常・EXどちらでも
利用でき、既定は一曲で終了します。普段のHelperは閉じ、選曲前に起動してください。

```powershell
.\misc\Invoke-SdvxValidation.ps1 -DiagnoseCapture -CaptureMethod obs_websocket -DiagnosticDifficulty MXM
.\misc\Invoke-SdvxValidation.ps1 -DiagnoseCapture -CaptureMethod direct_window -DiagnosticDifficulty EXH
.\misc\Invoke-SdvxValidation.ps1 -DiagnoseCapture -CaptureMethod spout
```

起動後に検証版だけで接続先・対象ウィンドウ・回転設定を合わせます。リザルトが確定
しない場合は十分表示した後に Ctrl+C。新規ローカルフォルダ内の
`capture-diagnostics.zip` に `revision.txt`、受信ログ、判定、
`diagnostics/chart-detect`（曲決定への進入・読み取り試行・離脱、バッジとレベル）、
`diagnostics/result-detect`（判定領域の距離、実際の回転・入力/補正後寸法、
OCR読み取りの成否と判定領域）、`diagnostics/terminal-detect`（プレー終了直前と
元の終了後15秒以内の画面判定アンカー、縮小した中央レーン、回転情報。APIの対応付け期限10秒は変更なし）および
件数制限付きライブ診断をまとめます。完走演出かどうかはこの診断から切り分けます。
設定・DB・認証情報・全画面は梱包せず、自動送信しません。実画像の共有先は非公開に限ります。

## 開発フロー

S1の既存Draftを維持し、認証情報をビルドから分離する前提PRをその上に置きます。
S2a（ローカルAPI）、S3（NIC列挙）、S4（更新ZIP検証）はその前提ブランチを
baseに、S2b（ライブスコア、R12まで）はS2aをbaseにします。
修正は原則として該当Draftと同じ作業ブランチにpushし、修正のたびにPRを作りません。

同じ修正を `test/sdvx-integration` にも検証付きで反映し、
履歴を書き換えずfast-forwardでpushします。mainへの直接push、PRマージ、
Releaseの作成はこの検証フローでは行いません。
Windowsの検証用Artifactは統合ブランチのActionsのみが生成します。
元キャプチャ、設定、DB、受信ログをPRやArtifactに入れないでください。

実行環境にホスト側の資格情報を置く必要がある場合は
[ビルドと認証情報の分離](package-credentials.md)を参照してください。

### CI Artifactから確認する場合

[Windows統合ビルドの実行一覧](https://github.com/dj-kata/sdvx_helper/actions/workflows/windows-validation.yml)
で対象コミットの成功を確認し、Artifactを新しい検証用フォルダへ展開してください。
同梱のZIPから取り出したexeの隣にある `validation-revision.txt` が対象コミットと
一致することを確認します。配布物に設定・DB・認証ファイルは含みません。

既存のHelperを閉じてから、展開先で次を実行します。既にあるフォルダを上書きせず、
起動後に検証版の設定だけで開発者向けAPIを有効にしてください。

```powershell
$PreviousProfile = $env:SDVX_PLAY_SCORE_CALIBRATION
try {
    $env:SDVX_PLAY_SCORE_CALIBRATION = (Resolve-Path '.\validation-profile.json').Path
    Start-Process -FilePath '.\sdvx_helper.exe' -WorkingDirectory (Get-Location).Path
} finally { $env:SDVX_PLAY_SCORE_CALIBRATION = $PreviousProfile }
```

ソースの検証ワークツリーから、検証版に設定したポート（例は8770）と、
未作成のローカルログパスを指定して受信します。

```powershell
$RunId = [Guid]::NewGuid().ToString('N')
$Log = Join-Path $env:TEMP "sdvx-$RunId-events.jsonl"
$Summary = Join-Path $env:TEMP "sdvx-$RunId-summary.json"
uv run --isolated --locked --python 3.12 python -X utf8 -B -m misc.verify_r12_live --port 8770 --log $Log --summary $Summary
```
簡単にビルド・起動・収録まで行う場合は、上記の `Invoke-SdvxValidation.ps1` を使ってください。

## ピボット縦画面での確認と任意の追加診断

主対象は縦画面です。通常とEXで各1プレー、曲情報、プレーID、確定通知とDBの
保存内容を照合します。API無効時も同じ内容が一度だけ保存されることを確認します。
横画面・回転なしの低解像度での追加採取は任意です。

```powershell
.\misc\Invoke-SdvxValidation.ps1 -DiagnoseCapture -CaptureMethod direct_window -DiagnosticDifficulty EXH
```

EX表示で1プレーし、結果画面を維持します。未確定時はCtrl+Cで記録を終了します。
回収先は既定で `%LOCALAPPDATA%\SDVX-Helper-Validation\<実行フォルダ>\capture-diagnostics.zip`。
個人情報を含むためローカルに保管し、公開しないでください。

- `diagnostics/result-detect/frames.jsonl` の normalization に輝度境界、適用可能な場合の
  縦横比候補、採用領域、理由を記録します。該当フレームの images.footer は正規化前の
  下端中央のグレー画像（最大96×48、結果診断は最大24件）です。
- `diagnostics/live-score.jsonl` の frame で live-hud の画像と対応します。EXでは5桁の
  範囲だけを保存し、ex_digits は左から0〜4（3が十の位）。明るい数字用の上位2候補と
  薄いゼロ用の距離は別です。raw、guard_after、snapshot_only を確認し、配信イベントの
  session_id、play_id、sequence を api-events.jsonl と照合します。対照20、直前16、
  欠測32、直後16枚が通常とEXを合わせた上限です。同じフレームは重複保存しません。
  未読値は補完しません。
