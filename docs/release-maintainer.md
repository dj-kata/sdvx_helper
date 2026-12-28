# メンテナー向け：Windows 正式版リリース

従来の更新機能が参照する GitHub Releases を、Actions の **Bundled calibration**
で公開します。通常版 ZIP は、手動ビルドで配布していたものと同じ名前・構成です。
このワークフローの導入自体では版上げ・タグ作成・公開を行いません。

## Portal 連携の暫定対応

main の通常 push・手動通常ビルド、タグ push、手動公開、手動の配布前検証では、凍結後の専用ステップだけに
Actions Secret `SDVX_PORTAL_DISTRIBUTABLE_VALUE` を渡します。
Portal が受け付ける配布用のアプリ共通値を、前後空白・改行なしの1行で指定してください。
**配布先で復元できる値です。** 利用者のトークンや秘匿が必要な鍵は指定しないでください。
初回の実値同梱ビルド前にリポジトリの **Settings → Secrets and variables → Actions → New repository secret**
で登録します。Secrets は入力をソースやログに残さないための保管場所です。過去に配布した値は失効しません。

- 値が未設定・不正・同梱失敗なら Artifact 作成・公開前に停止します。合成値や非同梱版に切り替えません。検査ではリソースの形式と破損、元の値の
  UTF-8・UTF-16 列の混入を確認します。Portal での有効性は判定できません。
- 正式版の Artifact と Release の両方に、同じ `sdvx_helper/portal-client.dat` を含めます。
  main の通常 push と手動通常ビルドの Artifact にも同梱します。PR（fork を含む）、main 以外の手動通常ビルド、ローカルの通常ビルドには含めません。
  通常検証時の exe 読み込み試験では一時展開先だけに合成データを配置します。
  非同梱 CI では正式版相当の一時コピーも再梱包・検査しますが、アップロードしません。
- 同梱版の起動時に、exe 隣の `portal_secret.txt` の内容が有効な同梱値と一致すれば
  確認なしで削除します。末尾の改行は LF または CRLF を1つまで許容します。
  手動で置いた同じ内容のファイルも対象になります。値が異なるファイル、リンク、
  他の作業フォルダのファイルは残します。削除できなくても起動を継続します。
  この処理は過去の ZIP に影響せず、配布済みの値も失効しません。

## 公開前の準備

1. 版上げ専用 PR で `version.txt` と、対応する `release-notes/v.X.Y.Z.md` を更新します。正式版は
   `v.X.Y.Z`（例：`v.2.3.0`、例示のみ）の1行です。余分な行・空白・プレリリース
   接尾辞を含めないでください。公開済み正式版より新しい番号が必要です。
   対応する Markdown は UTF-8（BOMなし）・LF・64 KiB以下の通常ファイルとし、空白のみ、
   制御文字（LF・タブ以外）、リンクファイルは不可です。例：

   ```markdown
   # 更新内容
   - 新しい機能の説明
   - 不具合修正の説明
   ```

   ファイル名はバージョンと完全一致させます（例：`release-notes/v.2.3.0.md`）。
   旧版へのフォールバックや自動生成ノートは使用しません。Actions のソース変更は不要です。
2. PR の Bundled calibration（固定依存回帰・通常版ビルド・ZIP検査・起動）を確認し、
   Artifactから通常版を隔離フォルダに展開して実機確認します。Markdown の欠落・不正、
   Gitの確定内容との差異はPR・通常push・検証専用の実行でも失敗します。
3. レビュー後に PR を main にマージします。以下の方法は**どちらか一方**だけを選択します。
   既存タグ・Release（下書きも含む）を再利用して公開することはできません。

## 公開せずに Portal の組み込みを確認する

[Bundled calibration](https://github.com/dj-kata/sdvx_helper/actions/workflows/bundled-calibration.yml)
の **Run workflow** で、確認済みの **main** を選択します。実行モードのプルダウンは3択で、初期設定は **通常ビルド** です。

| 実行モード (`mode`) | 結果 |
| --- | --- |
| 通常ビルド（既定） | main は配布用の値を含む Artifact を作成。他ブランチでは合成値による一時検証のみ、非同梱 Artifact を作成 |
| Dry Run | 実値を一時コピーのみに使用。Artifact・タグ作成・公開なし |
| 正式リリース | 登録済み Secret を自動使用し、検証済み ZIP を添付してタグと Release を公開 |

**Dry Run** と **正式リリース** は main 限定です。通常ビルドも同梱対象は厳密に小文字の main のみです（Actions の文字列比較は大文字小文字を区別しないため、Python の計画段階でも完全一致を確認します）。
不明な値、空文字、旧入力の混入は拒否されます。未指定時は通常ビルドです。
配布前検証は **Dry Run** を選びます。検証用 ZIP はダウンロードできません。
Windows ジョブの **Stage the distributable Portal client value for trusted builds or dry run** で
`Portal dry run PASS` を確認してください。公開ジョブはスキップされます。
登録した値と ZIP 内のデータの一致、平文混入検査、展開した exe による読み込み、
起動とローカル API の購読を確認します。値や検証用 ZIP はログや Artifact に残しません。
通常の失敗時も一時コピーを削除します。強制キャンセルやランナー障害時は
GitHub ホストランナーの破棄に依存します。未設定・不正時は失敗し、合成値には切り替えません。
配布前検証では依存の準備を Secret を渡す前に済ませ、検証用子プロセスに値を継承させません。

Portal 側による受理と公開権限は確認できません。正式公開では再ビルドするので、
検証後に対象のコミットや登録値が変わった場合は検証をやり直してください。

Actions 一覧の実行名にモードとブランチ・タグ・PR番号が表示されます。
実行概要では対象 ref・SHA、Portal 同梱・検証、ZIP 検査、アップロード、公開要求の結果を確認できます。
正式公開の結果は別の公開ジョブの概要で確認してください。失敗・キャンセル時は
タグや下書きの状態を確認するまでは再実行しないでください。

### main の通常ビルドを実機確認する

マージ後の main push の実行、または main の **通常ビルド** を使用します。
通常ビルドのための版上げ・リリースノート更新は不要です（既存の
コミット済み情報の形式検査は維持されます）。タグ・Release は作成しません。

1. Actions Summary の `Portal client: Included`、`ZIP verification: PASS`、
   `Artifact: Uploaded`、`Release: Not requested` を確認し、対象 SHA が main の実行と
   一致することを確認します。
2. Artifact を取得し、内側の `sdvx_helper.zip` を新規隔離フォルダへ展開します。
   exe 隣の `sdvx_helper/portal-client.dat` が存在することを確認します。内容は表示・共有しません。
3. 隔離フォルダで起動し、設定画面の Portal 連携が使用できることを確認します。
   既存の個人設定や DB を上書きしないでください。実際の Portal 通信の確認は利用者が行います。
4. タグ・Release が新規作成されていないことを確認します。

PR では実値を読み込まないため、Windows CI の合成値検証と、マージ後の実値検証は別扱いです。
main の Artifact から配布用の値を復元できるため、非公開確認には引き続き **Dry Run** を使用します。

## 方法A：PowerShell でタグを push

main の最新コミットを取り込んだ後、対象コミットとバージョンを確認します。
未コミットの変更があれば先に整理してください。

```powershell
git switch main
git pull --ff-only origin main
if ($LASTEXITCODE -ne 0) { throw 'main update failed' }
$sha = (git rev-parse HEAD).Trim()
$raw = Get-Content -LiteralPath version.txt -Raw
if ($raw -cnotmatch '^v\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:\r?\n)?\z') {
    throw 'Invalid formal version'
}
$tag = $raw -replace '\r?\n\z', ''
git log -1 --oneline
$tag
# 内容と番号が正しいことを確認した後にのみ実行
git tag -a $tag $sha -m "Release $tag"
if ($LASTEXITCODE -ne 0) { throw 'Tag creation failed' }
git push origin "refs/tags/$tag"
```

軽量タグでも注釈付きタグでも動作します。削除・強制更新イベント、main に未取り込みの
コミット、バージョン不一致、不正タグ（テスト・プレリリース）は正式公開できません。

## 方法B：Actions の手動公開

[Actions の Bundled calibration](https://github.com/dj-kata/sdvx_helper/actions/workflows/bundled-calibration.yml)
で **Run workflow** を開き、ブランチを **main** にします。
**正式リリース** を選択して実行します。登録済みの配布用 Secret が自動で使用されます。
タグ名は開始時のコミットの `version.txt` から取得するため入力不要です。
リリースノートもそのコミットの対応する `release-notes/v.X.Y.Z.md` を使用します。
検証後に同じ SHA に新規タグを作り、その実行内でリリースします。
通常ビルド（既定）は読み取り専用の検証・Artifact作成のみです。main では Portal クライアントを同梱します。
**初回導入後は通常ビルドで実行**して、新しいフローの通常版を確認してから公開してください。

## 配布・失敗時の扱い

Actions からダウンロードする外側の `sdvx-helper-regular-<SHA>.zip` は Artifact の
容器です。その中の `sdvx_helper.zip` を展開すると、直下に `sdvx_helper/` が1つあり、
exe、version.txt、play-score-calibration.json、lib/ などが入っています。
Release には内側の `sdvx_helper.zip` 1点だけを添付します。GitHub自動生成のソース
アーカイブは別扱いです。内側 ZIP のSHA-256は検証ログに出力されます。
公開ジョブでは同じZIPをダウンロードし、再梱包せずハッシュ・版・タグ・mainの
祖先関係を再確認します。アップロード後にもGitHubのasset digest・サイズを確認し、
全条件が満たされた下書きだけを正式版 Latest に変更します。
リリースノートはビルド対象コミットの Git blob から取得し、検証・公開ジョブで
SHA-256を照合します。Markdown本文は直接Releaseのbodyに設定し、自動生成ノートは
無効です。下書き作成直後・公開直前・公開後に本文を照合します。
公開後はReleaseページのタイトル・タグ・本文が対応するMarkdownと一致し、
`sdvx_helper.zip` が1点であることと、検証ログのハッシュを確認してください。

公開ジョブは両経路・全バージョンで共通の同時実行制御を使用します。
複数の公開を同時に予約しないでください（Actionsは保留中のジョブを取り消す場合があります）。
PR・通常のpush・通常ビルド・Dry Runには書き込み権限がありません。
タグとReleaseを手動で変更する別の操作も公開中には行わないでください。

- Markdown検証失敗: エラーの版・ファイルパス・理由を確認し、対応するファイルを
  新しいPRで修正してCIを通してください。手動公開ではタグ作成前に停止します。
  タグpushで既にタグが存在する場合は強制移動せず、新規版または個別復旧を判断します。
  本文が下書き作成後に変化した場合も公開を停止します。
- ビルド・テスト失敗: 公開ジョブは実行されません。タグpush経由なら既存の新規タグだけが
  残ります。正しい同一タグ/コミットで、下書きがなければ元のタグpush実行を再実行できます。
- 手動実行でタグ作成後に失敗: 次の手動実行は既存タグを拒否します。
  Actionsのエラーとタグの指すコミットを確認してください。下書きがない場合も、
  自動でタグを動かさず、検証済みの新規バージョンを用意するか個別に復旧方針を判断します。
- 下書きが残った場合: 未公開です。失敗したasset・対象タグ・SHA-256を確認します。
  既存の下書きを上書きする再実行は拒否されます。管理者が明示的に状態を整理するか、
  新規バージョンでやり直してください。公開済みRelease/assetを差し替えたり、
  タグを強制移動・削除したりしません。
- 公開操作の応答が途絶えた場合: GitHubのReleaseページで現在の状態を確認し、
  二重実行しないでください。すでに公開済みの版は変更しません。

実際の公開にはリポジトリの Actions 設定で標準 `GITHUB_TOKEN` の
`contents: write` が許可され、タグ保護ルールも新規タグ作成を許可している必要があります。
新規 PAT や利用者の Portal トークンは不要です。権限やルールにより拒否された場合は
既存公開版を保持したまま停止します。
