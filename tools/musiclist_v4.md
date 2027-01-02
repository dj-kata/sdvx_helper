# v4 統合マスタ（PR C）

一般利用は配布ZIPを通常どおり展開して起動。初回オフラインでも同梱版で起動する。正式な内蔵承認が有効で「言語 → ゲーム画面は日本語（Spout・今回のみ）」をオンにしたSpout選曲のみ4枠で16×16を優先。再起動・入力方式・送信元変更時に解除。SDVXH_SELECT_MODE=legacy で再起動すれば従来方式に固定。判定閾値・譜面キー・既存スコア・VF・Portalの独立マスタは変更しない。

## 生成・差し替え

開発者用。リポジトリ直下、Windows版uvの固定依存環境で実行する。登録用のv3は信頼できる固定コミットのものだけを使い、登録結果や画像の作業先はリポジトリ外に置く。出力先は親を含め自分が管理する通常パスを指定する（既存出力は検証成功時に置換）。

```powershell
# $uv = .env の WUV に指定した Windows 版 uv.exe
$addon = Read-Host '登録済み addon.json の絶対パス'
$tmp = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
New-Item -ItemType Directory -Path $tmp | Out-Null
function Master4 {
  & $uv run --isolated --locked --no-env-file --python 3.12 python -B -m tools.musiclist_v4 @args
  if ($LASTEXITCODE) { throw 'master check failed' }
}
Master4 --v3 resources/musiclistv3.sdvxh --addon $addon --out "$tmp/a"
Master4 --v3 resources/musiclistv3.sdvxh --addon $addon --out "$tmp/b"
Master4 --from-v4 "$tmp/a" --out "$tmp/c"
if (@((Get-FileHash "$tmp/a","$tmp/b","$tmp/c").Hash | Sort-Object -Unique).Count -ne 1) { throw 'not reproducible' }
Master4 --verify "$tmp/a"
```

初版の外側SHA-256は a53c96f0d9a02fafd04e6616bcd7f349944cead013890d9ad1cc7b8e3aa88a5e。通常6,981、固有値3,686、例外3群（見本数1/2/1、全て未完）。初版検収値であり将来の件数条件ではない。次回、同じv3への追加登録は下記のように**全登録を含む**新addonで別ファイルを作る。差分だけでは置き換えない。

```powershell
Master4 --from-v4 resources/musiclistv4.sdvxh --addon $addon --out "$tmp/next"
Master4 --verify "$tmp/next"
```

v3変更時は登録・履歴の整合を確認し、新しいv3に対し正式に再作成したaddonを使う。SHAだけの変更は禁止。検収後に --from-v4 と --out resources/musiclistv4.sdvxh で反映。旧アプリ用のv2/v3公開パスを削除しない。配布前に通常ビルドで同梱版とcheckoutの一致、旧版の非同梱、更新コピー、別cwdでの起動を確認する。通常ZIPには単独のaddonや個人作業資料を入れない。

## 形式・PR Dへの引継ぎ

標準ライブラリだけで検査可能。ZIP_STORED、直下に musiclistv3.sdvxh / addon.json / approval.json / manifest.json の順。ZIP属性とJSONは生成CLIの正規形限定。外側8 MiB、v3 2 MiB、addon 5 MiB、承認65,536 bytes、manifest 8 KiB、bz2展開後8 MiB。v3は現行のプリミティブ型・命令のみ許可。形式拡張は別レビュー。manifestは自身以外のサイズとSHAを保持。SHAは署名ではなく整合性のみ。配布元は公式mainのHTTPSとローカル保存先の信頼を前提とする。

```python
from src.musiclist_v4 import bounded, verify, digest
b = verify(bounded("resources/musiclistv4.sdvxh"))
print(b.sha, digest(b.v3), digest(b.addon), b.approval is None)
```

addon.masterは内側v3のSHA。外側SHAは版比較専用。承認はUTF-8 JSONのnullまたはオブジェクト。重複キー・非有限数・欠落・サイズ超過・manifest不一致は全体を拒否。承認バイト列は再整形しない。容器の検証と[優先判定](select_hybrid.md)の承認照合は別。未知版・候補は無効。初版は承認なし。現在の同梱版は限定承認済み。マージ前にmainの承認なし版を取得すると従来方式に戻るため、同梱確認は初回オフラインで行い、更新後のログと区別する。開発時は SDVXH_SELECT_MODE=shadow で内蔵値を比較、SDVXH_SELECT_LOG=1 でローカル記録。外部試験は SDVXH_SELECT_ADDON を指定し、従来通り条件・承認を別途指定。外部不正時は内蔵に切り替えない。同一版・同一条件・同一外部パスの既検証索引のみ再読込失敗時に保持可能。本体は同じURLのまま、内側両SHA、方式、条件、版、各枠評価を独立照合する。意味不一致なら承認だけ無効にし、新版に旧判定を持ち越さない。

### R1 受け渡し

`encode(v3, addon, approval=b"null")` → `verify(raw)` → `Bundle.approval_raw`（原本bytes）と `Bundle.approval`（dictまたはNone）。承認だけの差も外側SHAで拾う。CLIの新規生成は既定null、--from-v4 では内側2入力が同じなら承認を保持、変更時は明示指定がなければ通知してnullに戻す。取消しはUTF-8のnullを --approval で明示する。下記は合成専用。候補・未承認素材の配信は禁止。

```powershell
$fixture = Join-Path $tmp 'synthetic.json'
[IO.File]::WriteAllText($fixture, '{"test_only":true}', (New-Object System.Text.UTF8Encoding($false)))
Master4 --from-v4 resources/musiclistv4.sdvxh --approval $fixture --out "$tmp/test-only"
Master4 --verify "$tmp/test-only"
```

### R2・R3 配布前

jacketは4枠それぞれ既存曲の8×8値が必須。addonは通常1件以上（部分登録可）。通常は全条件共通のため全例外見本から距離17以上が必要。対象枠の重複は登録時の approved_sources と確定キーで検査する。配布用songsやconditionだけから例外の枠は復元できない。前回の例外撮影を省いて外部addonだけを統合する場合も、対応する私用の証跡と照合してから配布する。

## キャッシュ・復旧

起動後にmainの resources/musiclistv4.sdvxh を1回確認。TLS検証あり、リダイレクト不可、試験URLはHTTPSまたはループバックHTTP限定。SDVXH_MUSICLIST_V4_URL はURL別の試験キャッシュ。%LOCALAPPDATA%/sdvx_helper/musiclist/配置パスのSHA/ に main.cache または test-URLのSHA.cache（未設定の保存ルートはホーム下 .cache）。同梱SHA＋LF＋v4を一体で原子置換。同梱SHA変更時は同梱優先、破損時は検証可能な前回版に復帰。キャッシュ無効時は同梱、両方無効なら起動停止。更新失敗時は次回再試行。同一外側SHAなら再発行しない。単調な世代保証はなく、公式mainの正常な差し戻しも取得する。

障害時は終了後、通信を止め、該当配置のキャッシュだけを退避し、検証済みの配布ZIPを新規先に展開して同梱起動を確認。設定やDBは消さない。配信元の復旧は正常なv4を固定コミットから復元し検証して別PRで戻す。確認までオンラインに戻さない。
