# 選曲認識の開発索引

- main のオフライン処理を追う → [提案仕様とテスト](specs/select-proposal.md)。操作の正本は [提案](../tools/select_propose.md)、[レビュー](../tools/select_review.md)、[登録](../tools/select_register.md)。
- 認識を変える → [修正手順](playbooks/modify-recognition.md)と[失敗事例](pitfalls.md)の対象部分。
- 未統合の自動収集を調べる → [PR #75 専用の検証条件](runbooks/select-collection-test.md)。統合時に版と手順を再照合する。

基本指示は [AGENTS.md](../AGENTS.md)。ここは同期・説明書公開の範囲外。原本や校正データ、個人別のログを置かない。

## 固有資料を残して v1.0.0 に戻す場合

1. 隔離ブランチで作業木・index・未追跡の変更を保全する。管理JSONの現行 `source_commit` を再導入用に控え、管理元で `git rev-parse 'v1.0.0^{commit}'` が `2efd7e5d073436296b3ddc96cafee1a22d56e10d` と一致することを確認する。
2. 管理元から `python tools/sync.py --target ../sdvx_helper --ref <固定SHA>` を使う（パスと山括弧部分は置換）。現行SHAに `--check`、旧SHAに `--dry-run` を付け、削除予定と導入先の `git grep -n 'development/' -- '*.md' ':!docs/development/*'` を照合する。旧SHAで同期し、同じSHAで `--check` を行う。
3. v1.0.0 にない参照を同じ変更で直す。AGENTS.md の検証報告と指摘対応はそれぞれ同梱の入口（README.md）と進捗管理（issue-workflow.md）に案内し、リンク名も合わせる。画像認識Playbookと自動収集Runbookの末尾は検証規約へのリンクを外し、報告内容を本文に残す。配布先への手動追加はしない。
4. `--check` は配布物の検査に限られる。AGENTS.md・engineering/・配布文書の相対リンクと見出しを別に照合し、差分を確認する。削除と上記の参照修正を含む意図した差分だけをコミットしてから再導入する。
5. 再導入は控えた開発版SHAで dry-run → 同期 → check。手順3の変更箇所だけを戻し、AGENTS.md から verification.md と review.md、両手順の末尾から verification.md に到達できることを確認する。後続編集を保ち、リンク・同期・説明書の strict ビルドを再確認する。
