# PR D｜T5 遷移・T6 連携（所有者のみ、各10～20分）

隔離ランチャーの --addon は試験専用。通常の内蔵shadowには不要。内蔵hybridは内蔵の正式承認のみを使い、隔離試験で有効化されることはない。

正式承認でも配布版の起動でもない。ゲーム表示が日本語かどうかはUI言語から推測できないため、ゲーム自体を見て確認する。通常起動では「言語 → ゲーム画面は日本語（Spout・今回のみ）」は未確認が初期値。Spout以外では無効。送信元名や取得方式の変更で解除。同じ送信元名で別の言語に切り替える前は手動で外す。承認がない通常版はチェックしても新方式を採用しない。

1. 通常版を終了。OBSのゲーム映像のみをSpoutで送る。配信、ポータル連携、外部送信、他アカウント切替、実データの取込はしない。ローカルの空き容量を数GB確保。Windows PowerShell 5.1でPR Dの**確認したHEADの作業ツリー直下**へ。Windows用uvの一時環境を利用。配布版にはこのランチャーを含めない。
2. 下記で起動する。ゲームの言語が日本語でない場合は実行しない。各試行で指定した作業親の下に一意の select-test-* を作る。Gitの追跡対象だけを指定SHAから展開し、その app 内に新しい設定と空DBを作る。原本の設定やスコアをコピーしない。実行中にaddonは変更しない。

```powershell
$ErrorActionPreference = 'Stop'
$line = @(Get-Content -LiteralPath .env -Encoding UTF8 | Where-Object { $_ -match '^WUV=' })
if ($line.Count -ne 1) { throw 'Check WUV' }
$uv = $line[0].Substring(4).Trim().Trim('"').Trim("'")
if ($uv -match '^/mnt/([a-zA-Z])/(.+)$') { $uv = $Matches[1] + ':\' + $Matches[2].Replace('/','\') }
if ($uv -notmatch '^[A-Za-z]:\\.*uv\.exe$' -or !(Test-Path -LiteralPath $uv -PathType Leaf)) { throw 'Windows uv.exe required' }
$head = (Read-Host 'PR D 検証対象 HEAD 40桁').Trim()
$addon = (Read-Host '検証用 addon.json のフルパス').Trim('"')
$parent = (Read-Host '原本・アプリ外の作業親フォルダ（既存）').Trim('"')
$sender = 'Spout_OBS_Filter' # 実際の送信元名に変更
& $uv run --isolated --locked --python 3.12 python -I -B tools/select_transition.py --head $head --japanese --addon $addon --parent $parent --sender $sender --seconds 600
if ($LASTEXITCODE) { throw '試験未完了' }
```

3. TEST ONLY に続く trace の場所を控え、T5/T6 TESTウィンドウと選曲時の trace.jsonl の comparison.switched=true、beginのHEAD・addon・masterを確認。仮の4枠許可を隔離プロセスでだけ注入し、画素処理・採否・登録は通常実装を通す。更新、未知曲Webhookは試験プロセスで抑止。未確認・legacy・欠落時は試験を合格にしない。
4. T5：上下30曲、高速10秒×3、左右10曲、3/4譜面往復5回、BEST切替5回、フォルダ3回、別画面・暗転・欠落・復帰を数回。滞在時は正しい曲・枠へ戻ること。trace.jsonl は event ごとの経過時間・UTCナノ秒と、選曲時のSpout読出世代/連番(sample)、画像ファイル名、判定、タブ差、距離を記録。画像はジャケット、左右曲名、4タブの順。sampleは送信元の新規フレーム保証ではない。アプリが観測した約100ms周期の選曲読取（F7も含む）を同一画像でも記録し、GPU全フレーム収録はしない。tickは選曲読取なし、registrationはDB追加の試行結果。comparison.shadow_nsは照合、read_nsはスコア等込み、record_msは記録準備・画像書込（JSONL追記を除く）。記録開始から最大600秒。停止表示・書込失敗や起動異常、欠測で必要な観測が足りなければ新規実行。判定困難な遷移を通常精度に加えない。誤確定は登録なしでもevent番号と前後を保存。
5. T6：独立起動でスコアビューワの編集・自動登録を有効にする。app/template の history_cursong.html、nowplaying_v2.html 等を開き、同曲・難易度、手動登録、自己ベスト、ジャケット、WebSocketを確認。例外曲で保留時に旧表示が消え、再接続や非表示でも前曲の再送・再試行・自動登録なし。保留時は手動選択と必要な再確認のみ。再認識・再表示、選曲→プレー→リザルトの曲決定と従来結果も確認。ウィンドウ終了まで確認し、実機で確認した項目だけ checks.json の T5/T6 に記入。試行日時、HEAD、抜け、異常の有無と該当event番号を notes に残す。
6. trace の内容を手元で確認し、必要な診断行と問題の前後の切り出しだけを個人情報・映り込み確認後に非公開ZIPで共有。app、DB、設定、認証、通常ログを含めない。正式承認操作なし。試験終了後は通常アプリを通常通り起動。隔離先は確認完了までローカルで保管。
