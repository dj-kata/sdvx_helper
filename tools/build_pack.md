# Pack Collector 梱包手順（依頼者専用・Windows x64）

通常アプリ用 ZIP とは別物。Portal の設定も配布元の DB も不要。成果物に実際の校正は付かず、そのままでは入力前に停止する。OBS + Spout_OBS_Filter が必要。協力者には梱包後の ZIP と同梱の [1枚手順](pack_guide.txt) だけを渡す。

## 公開 CI：未校正のベース

1. レビュー済みのコミットを確認する。Actions → **Pack Collector (Windows)** → **Run workflow** で対象 ref を固定して実行（手動起動は定義が既定ブランチに入ってから）。PR では変更パスに応じた自動試験。PR の SHA は仮想マージ版で、配布には正式に確認したビルドを使う。
2. 成功した実行のログで `Collector source:` が対象 SHA と一致することと、最後の `SHA-256:`（内側の ZIP）を確認。Artifact `pack-collector-base-<SHA>`（7日）をダウンロードし、外側だけを展開。内部は `PackCollector-base.zip`、その `.sha256`、`pack_guide.txt`。CI は日本語・空白を含む別パスへ展開して凍結版の模擬収集、校正欠落時の停止と合成校正の検査を行う。合成校正は ZIP には戻さない。
3. 通常リリース、Portal への接続・秘密情報、実際の入力や画面は使用しない。CI 成功は実機での収集成功を保証しない。

## 非公開・ローカル梱包

実データで確認済みの right-v2 相当の校正 JSON と、そこから相対参照する PNG を元の階層で用意。左欄 0〜9、右欄 nov/adv/exh/APPEND の各枠に有効な枠名・レベルの参照が必要。全レベルの網羅やラベルの正解は判定できない。JSON の SHA と実測に使用した参照一式を照合し、参照画像が再配布可能であること、個人情報を含まないことを目視でも確認する。権利不明なら配布しない。校正や成果物はリポジトリ外に置き Git・CI に渡さない。

信頼済みの同一コミットを Windows でチェックアウトし、ルートで Windows 版 uv を使用する。例のパス・ハッシュは置換する。

```powershell
uv run --isolated --locked --no-env-file --python 3.12 python -m tools.build_pack_release "D:\作業\PackCollector-base.zip" "D:\非公開\right-v2.json" "D:\作業\PackCollector-ready.zip" --sha256 "<ログのベースZIPの64桁SHA-256>" --allow-redistribution
if ($LASTEXITCODE -ne 0) { throw "梱包失敗。配布しないこと" }
Get-FileHash "D:\作業\PackCollector-ready.zip" -Algorithm SHA256
```

- ハッシュを確認したベース内の exe を実行するので、不明な ZIP、無関係な PR 成果物や未確認版は使わない。依存取得後の処理はローカルのみ。新しい ZIP 名を使う。
- 検証済みのラベルと RGB 画素のみで `PackCollector/calibration/right.json` と `refs/<SHA256>.png` を再構築する。写真の画素そのものは残る。元ファイル名や PNG メタデータは引き継がない。参照画素の一致・生成後の識別子（Profile ID）を確認し、提出物との照合用に梱包版の校正も依頼者が保管する。
- 生成 ZIP を展開した exe の `--check-calibration` が成功した場合だけ出力する。最終 SHA-256 を隣の `.sha256` と照合し、別フォルダで既知パックの実機試験を行う。曲数、全枠、フォルダ停止、画質、F9・フォーカス喪失、提出 ZIP の再読込を照合後、許可された協力者 1 名でまず小規模に試験。公開リリースはしない。
