# 選曲画面の比較モード

16×16の採用を検証する場合は[併用モードの承認手順](select_hybrid.md)を参照する。

設定なしの legacy では8×8だけを照合する。shadow では同じ補正済みフレームを16×16でも調べる。返却する曲名、未認識、難易度の補正、表示用ジャケットは常に従来どおり。16×16の順位は診断専用で、スコア登録・保存・配信には渡さない。

## Windows PowerShell

[登録手順](select_register.md) で作成した通常版 addon.json をリポジトリ外に置く。デモ版は読み込めない。次の設定を行ったシェルからアプリを起動する。

```powershell
$env:SDVXH_SELECT_MODE = 'shadow'
$env:SDVXH_SELECT_ADDON = (Resolve-Path '..\review\addon.json').Path
$env:SDVXH_SELECT_CONDITION = 'jp_v1'
$env:SDVXH_SELECT_LOG = '1'
```

同じ見本で all と地域別定義の種別・候補曲集合・網羅性が矛盾すると、追加データ全体を拒否する。表示条件は手元の例外定義に合わせる。指定時はその条件と all、未指定時は全条件を診断に含める。
ログは明示的に 1 を指定したときだけ log/select_shadow.jsonl に追記する。無効時も比較結果はメモリ内に保持する。
起動時と楽曲DBの再読込時に追加データを検証する。差し替えのみでは再読込しない。
読込失敗時は同じマスタ SHA-256 と表示条件の直前の正常な索引を使い、なければ8×8だけで続行する。
停止時は次の設定で再起動する。既存DBの変更や復元は不要。

```powershell
$env:SDVXH_SELECT_MODE = 'legacy'
Remove-Item Env:SDVXH_SELECT_LOG -ErrorAction SilentlyContinue
```

## ログの読み方

- master は楽曲マスタ、addon_sha256 は実際の比較に使用した追加ファイルのバイト列の SHA-256。再読込に失敗して前の索引を使う間は旧版の識別子を記録する。整形だけの変更でも値は変わる。
- legacy と shadow の key は各方式の先頭候補。leaders は同率首位を含む。distance は最小ハミング距離、gap は別譜面の次点との差。次点がなければ null。count は比較した譜面数。64ビットと256ビットの生の距離は方式内だけで比較する。
- legacy.accepted_key は距離10未満の旧判定（難易度補正前）。legacy.registered はそのキーの16×16登録有無。legacy.candidate_registered は距離超過でも先頭候補の登録有無を示す。各キーがなければ null。旧判定がなくても新方式は動く。shadow に採用判定はない。
- slot は画面から得た枠。tab_margin は上位2タブの画素総和差で、0なら同率。確率への換算はしていない。level は独立取得できず null。registered と total はこの枠の登録数と総数。
- reasons の single、tie、close、incomplete、flat はそれぞれ単独候補、同率、僅差、登録不足、一様な入力。exceptions は条件、見本との距離、候補曲、未収集候補の有無を保持する。no_image は曲を特定する証拠に使わない。僅差は差4以下、例外見本の記録は距離16以下という仮の観察範囲。精度や採用可否は未評価。
- legacy_ns は従来矩形の切り出し後の8×8照合、shadow_ns は16×16の切り出しから順位・例外評価まで。連続して時間以外の内容が同じ結果は記録を省く。ログには曲情報を含むため非公開で扱う。

## 再現試験

リポジトリ直下で Python 3.12 とプロジェクト依存を使う。

```text
python -m unittest discover -s tests
python -m tools.benchmark_select
```

ベンチマークは現行マスタの EXH 全件に合成値を割り当てる。10種類の合成フレームを両モードで交互に読み、各10回のウォームアップ後、各100回の read_from_select 全体を計測する。ログ書き込みは無効。出力の一致と比較件数を毎回検査する。実機のキャプチャやGUI、認識精度は測定しない。
