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
