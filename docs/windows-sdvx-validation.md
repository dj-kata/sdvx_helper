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
曲情報の引き継ぎだけを自動判定します。通常・EXのスコア、ローカルDBの保存・確定結果、
再購読後の表示は併せて確認してください。対象は検証用exeで、正式配布や自動更新の
対象にはしません。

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
