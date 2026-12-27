本レポジトリのv2ブランチでは、sdvx_helperというアプリの次世代版を作ろうとしている。
前のバージョン(../sdvx_helper_v1にある)との主な違いは以下
- Windows版uvを用いており、開発環境の構築が容易
- ライセンス的に今後の無償利用が不可能なPySimpleGUIをやめてPySide6でGUIを作成
- OBSを起動していない状態でも起動できるなど、v1の問題点を色々修正する予定である

Pythonについては、Windows版uvを使うようにして。
Windows版uvのパスは `.env` の `WUV` から読むこと。
.venvはWindows版uv専用とし、Codexは作成・更新・削除しないこと。
CodexがWSL/Linux側で検証用の環境を必要とする場合は.venv-agentを使用してよい。
ただしGUI起動、ビルド、実機動作確認はWindows版uvで行うこと。

v1の機能は全て網羅したい。
- 画面を自動取得し、コナステ版SDVXのプレーログを自動で取得する
  - プレーログを保存し、自己ベストやVOLFORCEなどを管理
  - リザルト画像を自動で保存する
- template内の各HTMLに情報を表示する
  - template以外のディレクトリのhtmlは本番用ではないので無視すること
  - v1ではajaxを使って通信していたが、websocketベースに変更したい。OBS以外のブラウザでも開けるように
  - 単曲の自己ベスト・プレーログ(history_cursong)
  - その日のプレーログ(today_result)
  - ライバルとの比較結果(rival)
- sdvx_helper portal連携
  - 曲情報db受信
  - ライバルスコア受信
  - portalへの自己ベストスコア送信
- スコアビューワ
  - 自己ベストを確認できる

また、以下のような修正を行っていく予定である。
- ランプ周りの処理など、文字列やリストに依存する処理を全て廃止し、クラスの機能で統一することでバグをなくす。

../inf_daken_counter_obswでも違うゲーム向けに同様のスレッド構成のプロジェクトを提供している。
必要に応じて参照してもよい。

## 検証と文書の扱い

- アプリの単体試験は WUV を設定して `make test` で行う。GUI・ビルド・実機と分けて記録する。
- docs/development/ は開発用で、公開説明書の翻訳・ナビゲーション対象から除く。
  更新時は管理元の tools/sync.py で同じ同期元を指定して --check を行い、説明書の strict ビルドも確認する。

## 共通開発運用ルール

開始時に [同梱の入口](docs/development/README.md) を読み、必要な規約だけを参照する。
正本は dj-kata/dev-workflow。適用版と元コミットは [管理情報](docs/development/.dev-workflow.json) で確認する。
外部最新版を無断適用しない。改善は管理元へ提案し、固有の補足は本ファイルに置く。
