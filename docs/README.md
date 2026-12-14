# 説明書の編集と確認

`docs/` の Markdown が原稿です。ナビゲーションの追加や並び替えはルートの `mkdocs.yml` を編集します。

日本語版は `docs/` 直下、英語版は `docs/en/` に同じファイル名で置きます。ページを追加するときは両言語の原稿を作り、`mkdocs.yml` の `nav` と英語の `nav_translations` を更新します。本文から同じ言語のページへは `[Game capture](capture.md)` のように相対リンクを使います。

## ローカルでプレビュー

リポジトリのルートで実行します。初回に説明書専用の環境を作成します。既存の環境を使う場合も、英語版の追加後は下記の `uv pip install` を再実行してください。

Linux・macOS

```bash
python3 -m venv --without-pip .venv-docs
uv pip install --python .venv-docs/bin/python -r requirements-docs.txt
.venv-docs/bin/python -m mkdocs serve --strict --dev-addr 127.0.0.1:8000
```

Windows PowerShell

```powershell
py -3 -m venv --without-pip .venv-docs
uv pip install --python .venv-docs\Scripts\python.exe -r requirements-docs.txt
.\.venv-docs\Scripts\python.exe -m mkdocs serve --strict --dev-addr 127.0.0.1:8000
```

ブラウザで [日本語版](http://127.0.0.1:8000/sdvx_helper/) または [英語版](http://127.0.0.1:8000/sdvx_helper/en/) を開きます。ヘッダーの言語メニューで同じページの翻訳に切り替えられます。Markdown を保存すると表示が再読み込みされます。

公開用ファイルを生成する場合は、同じ説明書用 Python で `-m mkdocs build --strict` を実行します。出力先は Git 管理対象外の `site/` です。

## GitHub Pages を有効にする

1. リポジトリの **Settings → Pages → Build and deployment → Source** で **GitHub Actions** を選択します。
2. リポジトリで GitHub 公式 Actions の利用が許可されていることを確認します。
3. 説明書の変更を `main` にマージします。

対象ファイルの変更を含むプルリクエストでは厳格モードでビルドを検証します。`main` への対象ファイルの push 後は、ビルドが成功すると GitHub Pages に公開されます。手動で公開する場合は **Actions → Documentation → Run workflow** で `main` を選択し、`deploy` を有効にします。

公開先は [https://dj-kata.github.io/sdvx_helper/](https://dj-kata.github.io/sdvx_helper/) を想定しています。

## 開発者向け補足（公開マニュアルの対象外）

### Spout2

Windows x64 でソースから起動する場合は Windows 版 uv で `uv sync --locked --python 3.12` を実行します。

### 未認識ジャケットの調査用通知

`.env.sample` にある難易度別の `SDVX_HELPER_UNKNOWN_JACKET_RESULT_*_WEBHOOK_URL` を `.env` に設定すると、曲名を認識できなかったリザルトを対応する Discord Webhook へ送信します。スコアビューワの編集モードから、未認識または曲の登録済みハッシュに一致しないジャケットを登録すると、`SDVX_HELPER_MISSING_JACKET_HASH_EDIT_WEBHOOK_URL` に送信します。空欄の通知先は無効です。

配布版で設定する場合は、実行ファイルの横に `.env` を置きます。開発用の `make build-sync` は、ビルド元の `.env` から通知先だけを `jacket_webhooks.env` に書き出し、同期先の実行ファイルの横へ配置します。その場所の `.env` に同じキーがある場合は、空欄を含め `.env` の値が優先されます。公開用 ZIP に通知先ファイルは入りません。
