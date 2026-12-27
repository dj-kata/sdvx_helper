# 再発を防ぐ確認方法

実際に起きた問題から、試験だけでは伝わらない判断を[書式](templates/pitfalls.md)で残す。
仮説は原因と分ける。類例は統合し、増えたら分野別に分け、仕様廃止時に整理する。

## ファイルの更新と復旧

[レビュー R1〜R3](https://github.com/dj-kata/dev-workflow/pull/5#issuecomment-8115279032) と
[切り戻し R5](https://github.com/dj-kata/dev-workflow/pull/5#issuecomment-8115450653) から抽出。
テスト名は管理元の tests/test_sync.py を参照。

|起きた問題|次に確認すること|修正と回帰例|
|---|---|---|
|R1 退避後に対応を登録すると、その間の割り込みで原本を失い得た|移動前に復元先を記録。置換の前後と復旧中にも割り込みを注入し、元のハッシュまたは復元可能な退避物と対応表を確認|74ba3b7 test_replace_boundaries、test_interrupted_rollback|
|R2 ディスクに見えない削除作業や競合を空きと誤認できた|HEAD・index・作業木を比較。ステージ前後の削除と未解決競合で書き込みを拒み各状態を保持するか確認|ed0dd3a test_staged_deletion、test_unmerged|
|R5 更新による削除も未確定の間は保護され、直後の逆操作が止まった|削除を含む往復を別環境で試す。意図した更新だけを確定してから逆操作し、旧版の全内容を照合。保護を解除して進めない|5455627 test_rollback_after_deletion|

## 異常系の偽陽性

R3 例外全般を許容すると、目的の検査を通過した後の別エラーでも試験が通った。
入力を一条件だけ壊し、例外型と対象項目、変更がないことを照合する。
目的の検査を一時的に外した隔離環境で試験が落ちるか確認する（8a52f0a test_invalid_metadata）。
