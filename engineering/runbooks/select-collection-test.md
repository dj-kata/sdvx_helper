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
まず ObserveDown（自動送信0回）のみ。READY 後にゲーム前面で F8 を離し、[PASSIVE] 後に手動で↓1回。
[PASSIVE_RESULT] の completed_move_confirmed と目視1行が揃わなければ停止。揃っても送信許可にはならない。
DiagnoseOne は別途許可した場合のみ新規出力で最大1操作。再送しない。

## 保留解除と個別の自動入力許可が揃った後だけ

[境界確認の正本](https://github.com/dj-kata/sdvx_helper/blob/bb495312823fc83e3220139da16c05894e613722/tools/select_collection.md#L303-L319)に従い Manual → Down 2曲 → All 2曲、安定後に連続10曲。3枠では EXH まで。4枠との往復で架空枠・二重保存がないことを確認。
末尾残り3曲から Count 3 は次の↓なし、4 はフォルダ到達後の撮影・追加入力とも0。先頭循環は別記録。全曲とパックを分ける。

異常時は F9 または Ctrl+C。フォーカス喪失・Spout途絶・飛びでは追加入力なしを確認し、自動再開しない。
停止を確認して最終確定枠とログを照合。異常出力は隔離し、既存データに差があれば上書きせず退避物から別の場所へ復元・比較する。
ログ・ZIP・画像は手元に保全し、版、校正識別子、目視移動、保存数、送信数、停止理由だけを匿名化して[報告](../../docs/development/verification.md)する。
