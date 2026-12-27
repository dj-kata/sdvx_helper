# 選曲で再確認する失敗事例

## main の登録用ディレクトリ

[R17](https://github.com/dj-kata/sdvx_helper/commit/47ed96a) では相対指定の走査起点と除外対象の表現が揃わなかった。
起点を正規化し、相対・絶対の両方で欠損、破損、遷移中の画像が評価に紛れないか確認する。
[相対パスの試験](../tests/test_pr74_relative_capture.py)と[境界例](../tests/test_pr74_relative_capture_edges.py)を対で実行する。

## 開発中の PR #75 限定

[当時の検証報告](https://github.com/dj-kata/sdvx_helper/pull/75#issuecomment-8115945094)に基づく。以下は main の機能ではない。

- R80（1114660）弱い緑の縁で保留用マスクが失われた。色差だけで範囲を広げず、連続する輪郭の裏付けと無彩色の対照を確認。通常認識を維持し、混在が続くと停止、一時的なら整合後だけ保存するかを[輪郭試験](https://github.com/dj-kata/sdvx_helper/blob/11146609593877d4ea1428d466a419eab91b064a/tests/test_select_collection_r80_contour.py)で見る。
- R82（298a4ce、試験補強 5bc38bf）横移動の連鎖が途切れると移動元の残像を否定する履歴が抜けた。直前フレームの情報と否定履歴を分け、読取不能を挟んでも残像を移動成功に使わず、別枠では履歴を切る。[連鎖の試験](https://github.com/dj-kata/sdvx_helper/blob/bb495312823fc83e3220139da16c05894e613722/tests/test_select_collection_r82.py)で両条件を見る。

R82 は再レビュー解消の報告あり。R80 修正の原本一式・Windowsでの再確認をこの記録で代替しない。
