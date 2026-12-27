# 選曲の画像認識を変更するとき

1. [現行提案仕様](../specs/select-proposal.md)、[照合](../../tools/select_hybrid.md)、[失敗事例](../pitfalls.md)から変更経路を選ぶ。対象SHA・tree、入力条件、校正セットを固定する。
2. 許可された原本を再圧縮せず隔離コピーし、ハッシュを控える。[既存の提案手順](../../tools/select_propose.md)で新しい出力先を使い、修正前の候補順位・距離・閾値・判定理由と期待値を対にする。原本不足は BLOCKED とし合成結果を分ける。
3. 対象の誤判定で落ちる最小回帰試験と隣接する正常対照を用意する。該当条件に修正を絞り、一律の閾値変更で別の経路を変えない。
4. 同じ原本と既存の全利用可能セットを再評価する。通常認識・保留・重複の変化を個別に比較し、保護データと固定コピーのハッシュも再照合する。

Linux の隔離コピー直下で固定依存を入れた .venv-agent を使う例（オフライン限定）。

```bash
py=.venv-agent/bin/python
"$py" -c 'import sys,PIL; print(sys.version,PIL.__version__)'
"$py" -B -m unittest discover -s tests -p 'test_select_propose*.py'
"$py" -B -m unittest discover -s tests -p 'test_pr74_relative_capture*.py'
```

変更経路の試験も追加し、広域変更なら tests 全体を対象にする。Windows側の単体試験は [AGENTS.md](../../AGENTS.md) の WUV と make test に従い、上記の対象と混同しない。
Pillow 固定版と報告環境が違えば別環境で同条件を比較。説明できない差が残れば完了を保留し、[検証規約](../../docs/development/verification.md)に沿い版別の件数・未実施・影響を報告する。
