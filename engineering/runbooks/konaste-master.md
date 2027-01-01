# コナステ版マスタの配布とスコア確認（#97 / #61）

## マージ前の配布判断

旧アプリは起動時に main の resources/musiclistv2.sdvxh を取得する。アプリ更新が任意の間は旧版が残るため、この差分をそのまま main に入れると旧レベルの記録が自己ベストから落ちる。SQLite に履歴は残る。配布経路の決定前はマージしない。

1. **推奨は配布先の分離**。保守者が旧 URL を 9a7836f の内容に固定し、この PR の補正済みバイナリを別の版付き URL に配置する。マージ前に、main の旧パスを変更しない差分に組み替え、新アプリの取得先・同梱元・提案ツールの参照先を同じ新版へ切り替える。旧アプリが新版を取得せず、新アプリは初回起動・更新後とも新版の指紋になることを隔離して確認する。現 PR のままではこの分離は未実施。
2. 同じ URL を使い続ける場合はバイナリ変更を後続 PR に分ける。補正コードを含むアプリを先行配布し、旧マスタでも集計できることを確認する。旧アプリへの配布を止められない限り、バイナリの公開は保留する。タグ発行だけでは旧版の自動取得を防げない。
3. 事故時は旧パスの配布物を以前のバイト列に戻す。旧アプリは再取得後に集計を確認する。履歴の一括書換えはしない。

旧コードと補正コードを一時 SQLite で比較した。対象11譜面を旧Lvで各990万CLEAR、Everlasting Message 第4枠を19・20で各990万CLEAR、未設定で9,999,999 CLEARとした合計14件。Portalなし。実ユーザーのVF予測ではない。

|アプリ|マスタ|自己ベスト譜面数|上位50寄与値合計|Everlasting Message 第4枠ベスト|
|---|---|---:|---:|---:|
|9a7836f|旧|12|4449|9,999,999|
|9a7836f|新|1|398|9,999,999|
|修正版|旧・新とも|12|4215|9,900,000|

## Windows PowerShell 5.1 でコピーを確認

アプリを閉じ、対象アカウントのストアを確認する。既定はアプリ直下の sdvx_helper.db、別ストアは accounts 以下の各ストアの sdvx_helper.db。共有ストアは1回だけ調べる。下記はソースのルートで実行する。個人ファイルと出力は公開しない。

```powershell
$ErrorActionPreference = 'Stop'
$uv = ((Get-Content -Encoding UTF8 .env | Where-Object { $_ -match '^WUV=' }) -split '=',2)[1].Trim().Trim('"').Trim("'")
if ($uv -match '^/mnt/([a-z])/(.+)$') { $uv = '{0}:\{1}' -f $Matches[1].ToUpperInvariant(), $Matches[2].Replace('/','\') }
$source = (Resolve-Path -LiteralPath ((Read-Host 'sdvx_helper.db').Trim('"'))).Path
if ((Test-Path -LiteralPath "$source-wal") -or (Test-Path -LiteralPath "$source-journal")) { throw 'Close all DB writers and verify the SQLite backup first.' }
$dir = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
$copy = Join-Path $dir.FullName 'check.db'
Copy-Item -LiteralPath $source -Destination $copy
$before = (Get-FileHash -LiteralPath $copy).Hash
& $uv run --isolated --locked --python 3.12 python -B -m tools.check_konaste_scores $copy
if ($LASTEXITCODE -ne 0 -or (Get-FileHash -LiteralPath $copy).Hash -ne $before) { throw 'Check failed' }
```

rows は全履歴件数。pending_20 と pending_unset は Everlasting Message 第4枠の保留件数。20には過去の誤記録とACのULTが混在し得る。元のリザルト画像や公式記録で確定するまで19に変換しない。Prayer と Prayer2、末尾空白を含む旧キーは別に確認する。

対象譜面の行は曲名・枠、保存Lv別件数、補正後Lv、プレー回数（CSVベストは回数から除外）、ベストのスコア・EX・ランプとVF寄与値を表示する。無関係な譜面、Portalやライバル情報を含む総VFの再現は行わない。Portal実応答は未確認。旧版で既に区別なく保存されたライバルキャッシュは、再取得前の内容から元の譜面を特定できない。

## 指紋更新と PR B

旧版の SHA-256 は 75ac319af635217ba3509738169b67b432d8561b168076a732624408888f6c78、新版は fe1dd343892f43cf2c89e998251a88bba96528a0eb7326f0ace63f611a3dc072。配布確定後に Get-FileHash resources/musiclistv2.sdvxh で同じ版を確認する。

- 旧登録先、addon、提案、レビュー、承認記録、校正と撮影原本を退避し、旧指紋や承認を手編集しない。
- [登録手順](../../tools/select_register.md)で新規作業先に charts と review を生成する。既存見本は原本・キー・Lvを照合して再登録する。旧 addon を新マスタに混ぜない。
- PR B で [提案](../../tools/select_propose.md) を新マスタ・校正・新規出力先で再実行する。ReviewNew を使う場合は新規 ReviewDir と対応する addon を指定する。7,017撮影を再提案し、[レビュー](../../tools/select_review.md)で目視確認後、新規出力先へ書き出して再登録する。指紋一致と承認を確認するまで旧承認で hybrid を有効化しない。
- 第4枠未観測の37候補、同枠ハッシュ重複（Grand Chariot と sparky spark の NOV・ADV、シアワセうさぎ・ぺこみこマリン と ホイホイ☆幻想ホロイズム の全4枠）は温存。例外・ジャケット修正は別作業。
