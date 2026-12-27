# 未統合の自動収集を検証する条件

[PR #75](https://github.com/dj-kata/sdvx_helper/pull/75) 専用。main やこの文書の導入ブランチでは実行不可。
[main統合後の記録](https://github.com/dj-kata/sdvx_helper/pull/75#issuecomment-8116296954)に対応する別の隔離環境でのみ使う。
[実機課題 #76](https://github.com/dj-kata/sdvx_helper/issues/76) の解決や操作許可を意味しない。

## 開始前の停止条件

1. Windows PowerShell で対象リポジトリ直下の `git status --short` が空か確認。
   `git rev-parse HEAD` が bb495312823fc83e3220139da16c05894e613722、
   `git rev-parse 'HEAD^{tree}'` が eac6e926330bc238e6eb3a775777acb06194a195 と一致し、キットの生成元・同梱手順・ファイルの照合ができなければ停止。別版は手順と回帰結果を更新して再判断する。
2. [.env の WUV と校正の準備](https://github.com/dj-kata/sdvx_helper/blob/bb495312823fc83e3220139da16c05894e613722/tools/select_collection.md#L7-L26)に従う。既存 .venv は変更しない。校正JSONと参照PNGの組・ハッシュを照合。原本、既存収集先、レビュー固定コピーを別媒体に退避して読み戻し、試行別に新規出力先を使う。
3. [オフライン回帰](https://github.com/dj-kata/sdvx_helper/blob/bb495312823fc83e3220139da16c05894e613722/tools/select_collection.md#L368)と[関連事例](../pitfalls.md)を確認。
   `.\tools\Collect-Select.ps1 -Mode All -Count 3 -Simulate` は人工2曲でキー送信なし。実画像や実機の成功に数えない。

## 通常巡回は保留

↓1回で2行進む現象を切り分け中。[観測手順](https://github.com/dj-kata/sdvx_helper/blob/bb495312823fc83e3220139da16c05894e613722/tools/select_collection.md#L181-L221)に従い、許可された監視者が Spout と前面ウィンドウを確認。
**Down と All は独立して判定する。** [系統別の判定条件と追加の停止条件](https://github.com/dj-kata/sdvx_helper/blob/bb495312823fc83e3220139da16c05894e613722/tools/select_collection.md#L395-L469)を各系統に適用し、試行ごとに新しい出力先を使う。

1. 各系統でまず `-ObserveDown`（自動送信0回）を行う。READY 後にゲーム前面で F8 を押して離し、`[PASSIVE]` 後に手動で↓1回。`[PASSIVE_RESULT]` の `completed_move_confirmed` と目視1行がともに必要。終了コード0だけでは判定できず、観測成功も送信許可にはならない。
2. 当該系統の明示許可がある場合のみ、Down と All を別々に `-DiagnoseOne` で最大1操作ずつ確認する。Down の行移動、All の NOV→ADV について、それぞれ正本の期待条件と目視を照合する。
3. **自系統の単発診断に成功した系統だけ**通常試験への移行を検討できる。他系統の結果で代用しない。未確認、不一致、矛盾、異常停止なら当該系統を止め、ログで影響範囲を確認する。共通の安全に影響する場合や影響を切り分けられない場合は両方停止。再送・逆補正・自動復帰は行わない。

## 通常試験には保留解除と系統別の明示許可も必要

単発成功だけでは開始しない。以下は上記条件を満たした系統の範囲に限る。

[境界確認の正本](https://github.com/dj-kata/sdvx_helper/blob/bb495312823fc83e3220139da16c05894e613722/tools/select_collection.md#L303-L319)に従い Manual 後、Down は2曲、All は2曲から安定後に連続10曲。両方を試す場合は Down、All の順。3枠では EXH まで。4枠との往復で架空枠・二重保存がないことを確認。
All で末尾残り3曲から Count 3 は次の↓なし、4 はフォルダ到達後の撮影・追加入力とも0。先頭循環は別記録。全曲とパックを分ける。

異常時は F9 または Ctrl+C。フォーカス喪失・Spout途絶・飛びでは追加入力なしを確認し、自動再開しない。
停止を確認して最終確定枠とログを照合。異常出力は隔離し、既存データに差があれば上書きせず退避物から別の場所へ復元・比較する。
ログ・ZIP・画像は手元に保全し、版、校正識別子、目視移動、保存数、送信数、停止理由だけを匿名化して[報告](../../docs/development/verification.md)する。
