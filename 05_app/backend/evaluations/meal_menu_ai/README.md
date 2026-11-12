# 献立表AI読取 精度評価

このディレクトリは、第20作業単位20-3の独立評価専用です。アプリ本体、No.7／No.8、A-3画面、開発DB・独立デモDBとは接続しません。評価結果を業務データへ登録する機能はありません。原本はこのディレクトリに固定された架空データだけです。

## 現在の状態

架空献立表12件と正解データを作成し、オフラインの単体テストを用意しました。現環境では`OPENAI_API_KEY`と`OPENAI_PROJECT_ID`が未設定で、専用APIプロジェクトの月額$5上限・`Enforce a hard limit`およびモデルアクセスも確認できていません。したがって有料API呼出しは行っておらず、読取精度・実処理時間・実使用量は未測定です。APIキーをチャットへ貼り付けず、評価専用プロジェクトとキーを利用者側で安全に用意してください。

## 構成

- `generate_fixtures.py`: 固定IDの資料、manifest、独立したgolden answerを生成・検証します。
- `fixtures/`: 12件の架空資料と`manifest.json`／`golden.json`。
- `eval_runner.py`: デフォルトはオフラインの事前確認のみ。`--execute`を明示した場合だけ、固定IDの資料を1件送信します。
- `test_eval.py`: 模擬応答、精度指標、出力異常、費用・回数ガード等のネットワークを使わないテスト。
- `.results/`: 実行結果・利用量台帳のローカル保存先。Git対象外。

資料は文字入りPDF 2件、スキャンPDF 2件、JPEG／PNG 2件、結合セル・注記等の複雑レイアウト2件、読取困難2件、対象月外・日付欠損の例外2件です。対象月は2026年12月です。golden answerはAI結果に合わせて変更しません。各ファイルは20MB以下、PDFは10ページ以下、入力形式はPDF／JPEG／PNGに限定します。印刷PDFには視覚画像に加え、文字検索を想定したテキスト層を含みます。スキャンPDFはラスタ画像です。

## オフライン検証

PowerShellでバックエンドの仮想環境から実行します。

```powershell
Set-Location 'C:\Project A\05_app\backend'
.\.venv\Scripts\python.exe evaluations\meal_menu_ai\generate_fixtures.py --verify-only
.\.venv\Scripts\python.exe -m unittest discover -s evaluations\meal_menu_ai -p 'test_eval.py' -v
.\.venv\Scripts\python.exe evaluations\meal_menu_ai\eval_runner.py
```

通常のrunner実行ではネットワークを使いません。資料一覧・ファイル制限・料金見込を表示し、API呼出件数は0です。

## 有料評価の事前条件

実測へ進む前に、評価専用APIプロジェクトで月額$5と`Enforce a hard limit`を設定し、選択モデルへのアクセスを確認し、直近10分以内のUsage dashboard値を読み取ってください。APIプラットフォームのハード上限も遅延なく絶対額で停止する保証ではないため、$3警告・$4停止を含めても実費を完全保証しません。予算状態に疑義があれば実行しないでください。モデルアクセスはアカウントで別途確認が必要です。

初回実測候補は`gpt-5.6-luna`、必要な場合だけMini比較に`gpt-5.4-mini`を使います。モデルの最終採用は評価結果をレビューしたユーザーが決めます。モデルIDや料金が変更されていないか、実測直前に公式モデル情報を再確認してください。

キーは環境変数`OPENAI_API_KEY`、対象は評価専用プロジェクトの`OPENAI_PROJECT_ID`で渡します。キーをソース、設定ファイル、ログ、Git、報告へ記録しないでください。runnerは公式HTTPS Responses endpointへ固定資料を直接送信し、Files APIを使わず、`store=false`を指定し、全実行で最大1リクエストだけ送ります。リトライ・Mini比較はそれぞれ明示した別実行です。

条件を確認した後、資料1件ずつ明示して実行します。例:

```powershell
$env:OPENAI_API_KEY = '<評価専用キーを安全なシェル環境から設定>'
$env:OPENAI_PROJECT_ID = '<評価専用Project ID>'
.\.venv\Scripts\python.exe evaluations\meal_menu_ai\eval_runner.py --execute --fixture-id MM-AI-01 --attempt-kind initial --platform-mtd-usd 0.00 --usage-checked-at 2026-11-11T00:00:00Z --budget-hard-limit-verified --model-access-verified
```

例中のキーやIDはプレースホルダーです。キーの値はコマンドライン履歴や共有ログに残さない安全な方法で設定してください。`--budget-hard-limit-verified`と`--model-access-verified`はプラットフォームで実際に確認してから指定します。Usage確認時刻が10分より古い、$4相当へ達する見込、48回上限、同一資料の再解析上限に該当する場合は停止します。Lunaは初回1回と明示再解析最大2回、Miniは明示比較最大1回／資料。合計上限は48回です。上限を使い切る必要はありません。通信後に結果を確認できない場合、未知費用をローカル台帳でブロックし、Usage dashboardで照合するまで次のAPI呼出しを許可しません。

## データ保護・結果の解釈

Responses APIへ送るのは合成した架空資料だけです。要求には`store=false`を設定しますが、これは不正利用監視等の保持を一切なくす設定とは異なります。APIプラットフォーム側のデータコントロールを確認し、保持条件を把握した上で評価してください。APIキー、原本バイト列、API応答全文は通常ログや結果JSONへ保存しません。結果には抽出候補、比較指標、response/request ID、処理時間、トークン数、料金推定を記録します。

実使用量はAPI応答usage、料金は公式単価に基づく推定です。料金推定は請求確定額ではなく、プロジェクト全体のUsage dashboard値と照合します。各資料の項目別一致、未抽出、余分な行、対象日と料理の組合せ誤り、判読不能項目への推測、要確認判定、想定職員修正項目を確認します。精度の合格基準はここでは設定しません。Codexはモデルの優劣・採用を確定しません。

`store=false`でもOpenAIの標準不正利用監視ログでは、別の保持条件が適用される場合があります。`store=false`の意味とデータ保持条件は[Responses APIリファレンス](https://developers.openai.com/api/reference/resources/responses/methods/create)および[データコントロール](https://developers.openai.com/api/docs/guides/your-data?popup=false)を参照してください。プロジェクト上限の挙動は[Projects管理ガイド](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform)で直前に確認してください。
