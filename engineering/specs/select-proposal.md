# main の選曲候補提案

基準 18ea3bb。対象は[オフライン提案](../../tools/select_propose.md)に限定。
[propose](../../tools/select_propose_match.py) は観測行とマスター・譜面情報から候補と判定理由を組み立てる。提案段階で登録を確定しない。

|条件と期待|[合成回帰試験](../../tests/test_select_propose.py)|
|---|---|
|通常入力で想定した候補・ハッシュになる|test_independent_expected_proposals_and_hashes|
|順位確定後にレベル不一致でも次点を繰り上げない|test_rank_before_level_filter_does_not_promote_second_place|
|重複と無関係な撮影を同一性の補強に使わない|test_duplicate_and_unrelated_capture_do_not_strengthen_identity|
|右欄の矛盾と未確認を区別し、数字の一部だけで確定しない|test_right_conflict_vs_unverified_and_partial_digit|
|CLI失敗時も保護対象を上書きしない|test_no_overwrite_protected_data_even_on_failure|

実画像全体の精度保証はこの合成試験では未整備。自動収集中の状態遷移は対象外。
