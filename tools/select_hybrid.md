# 選曲認識の併用モード

既定は legacy。hybrid の承認ファイルや実機用の閾値は同梱しない。
最初は [shadow](select_shadow.md) で別撮影の画像を評価する。選曲以外の画面と既存DBの形式は変わらない。

## Windows PowerShell での設定

登録用の通常版 addon.json と承認ファイルをリポジトリの外に置く。同じシェルから本体を起動する。

```powershell
$env:SDVXH_SELECT_ADDON = (Resolve-Path '..\review\addon.json').Path
$env:SDVXH_SELECT_CONDITION = 'jp_v1'
$env:SDVXH_SELECT_APPROVAL = (Resolve-Path '..\review\approval.json').Path
$env:SDVXH_SELECT_MODE = 'hybrid'
$env:SDVXH_SELECT_LOG = '1'  # 任意、ローカル診断
```

戻すときは `$env:SDVXH_SELECT_MODE = 'legacy'` で再起動する。画像の再収集やDBの巻き戻しは不要。
起動時と楽曲マスタの再読込時に設定を確認する。ファイルの上書きだけでは切り替わらない。

## 承認単位と手順

画面からレベルを独立して読めないため、nov、adv、exh、APPEND の枠全体を単位とする。第4枠の細分類や所持状況で分母を減らさない。
非公開の approval.json は次の構造。以下は無効なひな型で、数値の推奨値は含まない。

```json
{
  "screen": "select",
  "algorithm": "select_ahash16_v1",
  "version": "1",
  "master": "楽曲マスタのSHA-256",
  "addon_sha256": "追加ファイルのSHA-256",
  "condition": "jp_v1",
  "slots": {
    "exh": {
      "enabled": false,
      "limits": {"max_distance": null, "min_gap": null, "min_tab_margin": null},
      "verified_exceptions": {},
      "evaluation": {"independent": false, "tested": 0, "wrong": 0, "held": 0}
    }
  }
}
```

1. shadow 診断の master、addon_sha256、condition と版を転記する。表示条件の明示が必要。追加データやマスタ変更後に古い承認は自動継承しない。変更のない枠も対象キー、登録値、例外見本と適用条件を照合し、再確認してから新しい識別子で承認する。
2. 通常承認済み以外で、別撮影により検出・保留を確認した譜面だけを verified_exceptions に「譜面キー → 例外グループ名」の形で記録する。適用条件・対象曲が一致し、見本があり incomplete が偽のグループに限る。単に例外を定義しても埋まらない。通常と例外の二重指定は無効。
3. 16×16で最大距離 max_distance と最小次点差 min_gap を別々に校正する。難易度タブの画素総和の首位差 min_tab_margin も実測で定める。いずれも整数。距離は0〜255、次点差は1〜256、タブ差は1以上。境界値を含む。shadow の close は観察用で、切替後の次点差には承認値を使う。
4. 登録画像と別の撮影で検証する。BEST有無、共通画像、同曲別枠、地域差、異なる取得経路、未登録曲、暗転、取得断、スクロール中を含める。正解ラベルや候補から得たレベルは入力しない。方式別に正解・誤採用・未認識・保留を分け、未登録での誤採用、旧正解からの退行、改善を記録する。保留は正解に含めない。
5. 合格を確認した担当者が独立評価の総数 tested、誤採用 wrong、保留 held を記録し independent と enabled を true にする。誤採用ゼロで保留以外の評価が必要。これは担当者の申告であり、画像の独立性や試験内容は自動検証できない。全件登録だけでは切り替わらない。

## 結果の読み方

- 追加データを利用できるときは、未切替でも該当する共通画像と No Image を先に保留する。候補が1曲だけ、または不完全でも同じ。shadow と共通の見本距離16以内を保留対象にする。この範囲は暫定で、別撮影での確認が必要。
- 未切替なら従来の8×8に従う。未登録Aを両方式が同じ別曲Bとした場合、既知の例外を検出できなければ旧方式の誤採用が残る。一致は切替の根拠にならない。追加データ読込失敗時は同一マスタ・条件の直前の正常索引を再利用できなければ8×8に戻る。
- 切替済みでは難易度不確実、旧候補の実在しない譜面、距離超過、同率、次点なし、僅差、新旧不一致を保留する。条件を満たす同一譜面、または8×8未認識時の確かな16×16候補だけを1回採用する。
- 保留中は前曲を破棄し、OBSの新曲通知、ジャケット保存、F7、自動登録と再試行を止める。手動補正はビューワで曲名を選択し、枠・スコア・ランプを確認して追加ボタンを使う。
- 診断は log/select_shadow.jsonl に記録する。decision、held、switched、selected_key（既存の難易度補正前）と coverage を確認する。normal、verified_exception、missing の合計が total。比較ログの registered は通常画像だけを数える。無効な承認や未対応があれば switched は偽になる。

## 回帰試験

プロジェクト依存を導入した Python 3.12 で `python -m unittest discover -s tests` を実行する。
tests/test_select_hybrid.py の判定例は合成データ専用。8ケースの比較は仕様のテストであり、認識精度の推定や実機の切替承認には使えない。
