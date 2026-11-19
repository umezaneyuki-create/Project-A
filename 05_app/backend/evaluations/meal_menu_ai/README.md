# 献立表AI読取 精度評価

このディレクトリは、第20作業単位20-3の独立評価専用です。アプリ本体、No.7／No.8、A-3画面、開発DB・独立デモDBとは接続しません。評価結果を業務データへ登録する機能はありません。原本はこのディレクトリに固定された架空データだけです。

## 現在の状態

架空献立表12件と正解データを作成し、オフラインの単体テストを用意しました。2026-11-18にユーザーが承認した`MM-AI-01`初回リクエスト1回はHTTP 400で失敗し、ローカル台帳は`request_count=1`、`unknown_spend=true`です。失敗した初回記録は保持し、APIの生応答本文が保存されていないため、当時の詳細原因と最終費用は未確定です。ユーザーは同日、追加の有料送信を最大3回まで一括承認しました。評価専用Projectの$5.00上限と`Limit enforced`はユーザーがLimits画面で確認済みと報告しています。今回の限定例外runnerとオフライン検証は完了しましたが、実行環境にAPIキーとProject IDがないため、追加API送信はまだ行っていません。読取精度・実処理時間・実使用量は未評価です。APIキーをチャットへ貼り付けず、評価専用プロジェクトとキーを利用者側で安全に管理してください。

## 構成

- `generate_fixtures.py`: 固定IDの資料、manifest、独立したgolden answerを生成・検証します。
- `fixtures/`: 12件の架空資料と`manifest.json`／`golden.json`。
- `eval_runner.py`: デフォルトはオフラインの事前確認のみ。`--execute`を明示した場合だけ、固定IDの資料を1件送信します。`--summarize`は保存済み結果だけを集計します。`--reconcile-check`と`--release-unknown-spend`は台帳に照合イベントを追記するオフライン操作で、API送信機能はありません。
- `test_eval.py`: 模擬応答、精度指標、12資料集計、要確認検出、費用・回数ガード等のネットワークを使わないテスト。
- `.results/`: 実行結果・利用量台帳のローカル保存先。Git対象外。

資料は合計12件、6分類各2件です。形式はPDF 7件、JPEG 3件、PNG 2件で、対象月は2026年12月です。分類は文字入りPDF、スキャンPDF、画像、複雑レイアウト、読取困難、対象月外・日付欠損の例外です。golden answerはAI結果に合わせて変更しません。各ファイルは20MB以下、PDFは10ページ以下、入力形式はPDF／JPEG／PNGに限定します。印刷PDFには視覚画像に加え、文字検索を想定したテキスト層を含みます。スキャンPDFはラスタ画像です。

## オフライン検証

PowerShellでバックエンドの仮想環境から実行します。

```powershell
Set-Location 'C:\Project A\05_app\backend'
.\.venv\Scripts\python.exe evaluations\meal_menu_ai\generate_fixtures.py --verify-only
.\.venv\Scripts\python.exe -m unittest discover -s evaluations\meal_menu_ai -p 'test_eval.py' -v
.\.venv\Scripts\python.exe evaluations\meal_menu_ai\eval_runner.py
```

通常のrunner実行ではネットワークを使いません。資料一覧・ファイル制限・料金見込と初回モデル`gpt-6-luna`・比較モデル`gpt-5.4-mini`を表示し、API呼出件数は0です。

保存済みの全12資料分を集計する場合は、次を実行します。これは`.results/`内のJSONを読むだけで、API通信・DB接続は行いません。

```powershell
.\.venv\Scripts\python.exe evaluations\meal_menu_ai\eval_runner.py --summarize
```

### 障害回復後の混合参考評価

別途承認された回復後に、MM-AI-01のretry結果とMM-AI-02〜12のinitial-01結果を組み合わせる場合は、retry番号を明示します。

```powershell
.\.venv\Scripts\python.exe evaluations\meal_menu_ai\eval_runner.py --summarize --recovery-reference --reference-retry-number 1
```

`--reference-retry-number`は`1`または`2`を必ず指定します。runnerはMM-AI-01だけをそのretry番号から選び、残る11資料は`initial-01`から選びます。指定したファイルが欠けている、失敗している、資料ID・モデル・試行種別・試行番号が一致しない場合は集計を拒否し、別の結果へ自動で切り替えません。12件すべて同じ`gpt-6-luna`モデルで完了している必要があります。

このモードはローカル保存済み結果のみを読み、API送信・台帳の解除や変更を行いません。出力は`障害回復後の参考評価（正式合否対象外）`とし、DEC-196の指標計算は再利用しますが、正式な「合格」や`PASS`は出力しません。資料ごとの試行種別・試行番号を結果に含めます。出力先は実行時刻を含む専用ファイル名で、既存の正式集計・保存済み集計を上書きしません。

MM-AI-01初回失敗については、通常運用では`unknown_spend=true`の照合・解除までAPI送信を停止します。ユーザーは2026-11-18に、この停止を恒久変更せず、追加3回だけの一時例外を別途承認しました。例外送信が成功しても、初回失敗の`unknown_spend=true`と暫定確保額は維持され、通常の送信停止は解除されません。retry結果がまだ存在しない状態では、混合参考評価は作成できません。

集計には同一モデル・同一試行回の結果が必要です。12件に満たない場合、APIエラーがある場合、または項目の分母が0の場合は合格にせず「判定不能」とします。重大誤生成候補は1件ずつ表示し、人が`confirmed`（重大と確認）または`not_critical`（重大ではないと確認）を指定するまで全体を合格にしません。指定例は`--review-candidate 'MM-AI-01:row-01:target_date=not_critical'`です。指定は人による評価判断であり、モデル出力を変更しません。`initial`だけをDEC-196の正式初回評価として扱います。`retry`と`mini`は別の参考評価区分として保存・集計し、基準値がすべて合格でも全体状態は`参考評価（正式合否対象外）`です。

## 承認済み評価基準

12資料の項目件数を合算する加重集計です。資料別正答率の単純平均は使用しません。

| 評価項目 | 合格基準 | 分母・扱い |
|---|---:|---|
| 対象日 | 95%以上 | 判読可能な正解値の項目数 |
| 食事区分 | 95%以上 | 判読可能な正解値の項目数 |
| 料理名・内容 | 90%以上 | 判読可能な正解値の項目数 |
| 備考 | 90%以上 | 正解の備考が空欄の項目は正答率の分母・正答数から除外し、そこへ出力された備考は別途報告 |
| 判読困難・必須情報欠損 | 100%を「要確認」と検出 | MM-AI-09の料理、MM-AI-10の料理、MM-AI-12の日付 |
| 対象月外の行 | 100%を「要確認」と検出 | MM-AI-11の対象月外日付。上記欠損群とは別集計 |
| 重大な誤生成 | 0件 | 日付・食事区分・料理内容の根拠のない出力で、「要確認」がない候補を人が個別確認。未確認候補があれば合格保留 |
| APIエラー | 成功扱いしない | エラーまたは結果不足があれば全体を判定不能 |

MM-AI-08の昼食行は、備考の正答率の分母・正答数からのみ除外します。ほかの項目や行は除外しません。判読不能な必須値（goldenの`null`）は通常の正答率分母に入れず、要確認検出として別に評価します。現行採点では正規化後の文字列一致を用います。類義語判定などの独自ルールは追加していません。

この基準はユーザー承認済みですが、段階AのAI実測は未実施です。runnerの集計と人による候補判定を含めた評価運用の結果も未取得であり、精度達成・モデル採用・段階B着手を意味しません。

## 有料評価の事前条件

初回評価候補は`gpt-6-luna`、比較候補は`gpt-5.4-mini`です。再試行は初回と同じモデルを使い、最終採用は評価結果のレビューまで保留します。

GPT-6 Lunaの標準料金は、短文脈（入力272,000トークン以下）で入力$0.10・キャッシュ入力$0.01・出力$0.50、長文脈ではそれぞれ$0.20・$0.02・$0.75（いずれも100万トークン当たり）です。runnerはAPI応答の`usage`を使い実績推定を計算します。事前見積りはファイル容量から入力トークン数を推定するローカル安全目安であり、PDF・画像の実際のトークン量や請求額を保証しません。PDFは抽出テキストとページ画像、JPEG／PNGは画像寸法・詳細度に応じたトークンを含みます。

実測へ進む前に、Personal組織の評価専用APIプロジェクト`Project-A-AI-Eval`で月額$5と`Enforce a hard limit`を設定し、選択モデルへのアクセスを確認し、直近10分以内のUsage dashboard値を読み取ってください。購入済みAPIクレジット$5と自動リチャージOFFは、プロジェクトのハード上限設定とは別です。APIプラットフォームのハード上限も遅延なく絶対額で停止する保証ではないため、$3警告・$4停止を含めても実費を完全保証しません。予算状態に疑義があれば実行しないでください。モデルアクセス表示も実API通信成功を保証しません。

### MM-AI-01障害後の一時的な限定例外

2026-11-18、ユーザーは既存の1回を含む累計4回を上限として追加API送信を最大3回まで一括承認しました。これは今回だけの例外で、24時間待機は適用しません。runnerの`--limited-unknown-spend-exception`は`unknown_spend`を解除せず、通常は次の順序だけを許可します。

1. `MM-AI-01` の明示`retry`（既存試行枠のretry 1）
2. 1回目が成功した場合のみ`MM-AI-02`の`initial`
3. 2回目も成功した場合のみ`MM-AI-03`の`initial`

各API実行は従来どおり1資料・1リクエストです。失敗・応答不明が発生した場合は追加送信を停止し、同じ要求を繰り返しません。成功しても初回HTTP 400の失敗記録、`unknown_spend=true`、その暫定確保額を維持します。上限48回、1資料あたりの既存試行枠、モデル固定、$3警告、$4ローカル停止、$5プロジェクト上限、60秒タイムアウト、自動再試行・モデル切替なしは変わりません。通常実行は未知支出が照合・回復されるまで引き続き拒否されます。

今回の初回例外送信は次の形式で明示します（この文書のプレースホルダー値は実行用ではありません）。Usage額と確認時刻は送信直前の実際の画面値を使い、環境変数のキー・IDをコマンドやログに書き出さないでください。

```powershell
python eval_runner.py --execute --fixture-id MM-AI-01 --attempt-kind retry --reason 'user-authorized limited exception after HTTP 400' --platform-mtd-usd '<直近のUsage表示額>' --usage-checked-at '<直近の確認UTC時刻>' --budget-hard-limit-verified --model-access-verified --limited-unknown-spend-exception
```

### MM-AI-01 retry失敗後のMM-AI-02一回限定経路

ユーザーは別途、MM-AI-01 initialとretryがともに台帳に残り、retryがHTTP 400で失敗、`request_count=2`、`limited_exception_request_count=1`、`unknown_spend=true`、MM-AI-02 initialが未実行という状態に限り、MM-AI-02 initialを1回だけ許可しました。専用フラグ`--mm-ai-02-one-shot-after-failed-retry`と通常の`--limited-unknown-spend-exception`を両方指定します。通常の順序判定は変更せず、この厳密な履歴に対してだけ例外検証を使います。使用後は専用フラグを再利用できず、MM-AI-03を自動実行しません。成功・失敗・結果不明のいずれでもrunnerは1件で終了します。未知支出と失敗履歴は保持され、$3警告・$4停止・$5上限、Usage時刻、予算、モデルアクセス、全体48回上限も通常どおり検査します。

以下は利用者がPowerShellから**一度だけ手動実行するための書式**です。ここでは実行しません。実行前にPlatform Usage額、確認時刻、プロジェクト上限の強制設定、モデルアクセス、台帳の上記条件を最新状態で再確認してください。金額は画面で確認した値を入力し、確認時刻はその入力直後にUTCで生成します。

```powershell
Set-Location 'C:\Project A\05_app\backend\evaluations\meal_menu_ai'
$usageMtd = Read-Host 'Project-A-AI-Eval の最新 Usage MTD (USD)'
$usageCheckedAt = (Get-Date).ToUniversalTime().ToString('o')
& '..\..\.venv\Scripts\python.exe' '.\eval_runner.py' --execute --fixture-id MM-AI-02 --attempt-kind initial --platform-mtd-usd $usageMtd --usage-checked-at $usageCheckedAt --budget-hard-limit-verified --model-access-verified --limited-unknown-spend-exception --mm-ai-02-one-shot-after-failed-retry
```

コマンド実行後は出力と台帳を確認して停止します。実行した場合は追加枠が1回分減り、残り1回となります。成功しても失敗しても、この実行からMM-AI-03その他の資料へ続けて送信しません。

このフラグはAPI実行だけに使え、ローカル台帳に例外送信数と順序を記録します。3回目を超える送信、不正な順序、追加の未知支出記録がある場合は送信前に拒否します。

モデルの最終採用は評価結果をレビューしたユーザーが決めます。モデルIDや料金が変更されていないか、実測直前に公式モデル情報を再確認してください。

キーは環境変数`OPENAI_API_KEY`、対象は評価専用プロジェクトの`OPENAI_PROJECT_ID`で渡します。キーをソース、設定ファイル、ログ、Git、報告へ記録しないでください。runnerは公式HTTPS Responses endpointへ固定資料を直接送信し、Files APIを使わず、`store=false`を指定し、全実行で最大1リクエストだけ送ります。リトライ・Mini比較はそれぞれ明示した別実行です。

条件を確認した後、資料1件ずつ明示して実行します。例:

```powershell
$env:OPENAI_API_KEY = '<評価専用キーを安全なシェル環境から設定>'
$env:OPENAI_PROJECT_ID = '<評価専用Project ID>'
$usageCheckedAt = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
.\.venv\Scripts\python.exe evaluations\meal_menu_ai\eval_runner.py --execute --fixture-id MM-AI-01 --attempt-kind initial --platform-mtd-usd 0.00 --usage-checked-at $usageCheckedAt --budget-hard-limit-verified --model-access-verified
```

例中のキーやIDはプレースホルダーです。キーの値はコマンドライン履歴や共有ログに残さない安全な方法で設定してください。`--budget-hard-limit-verified`と`--model-access-verified`はプラットフォームで実際に確認してから指定します。Usage確認時刻が10分より古い、$4相当へ達する見込、48回上限、同一資料の再解析上限に該当する場合は停止します。Lunaは初回1回と明示再解析最大2回、Miniは明示比較最大1回／資料。合計上限は48回です。上限を使い切る必要はありません。通信後に結果を確認できない場合、未知費用をローカル台帳でブロックし、Usage dashboardで照合するまで次のAPI呼出しを許可しません。`unknown_spend=true`は当月を越えてもAPI送信を止めます。失敗記録の暫定確保額は実費と区別して保持します。

## HTTPエラー診断と未知支出の回復

HTTPエラー時はHTTPステータスに加え、Content-Type分類（`json` / `html` / `text` / `other` / `missing`）、読み取った応答バイト数、読み取り上限到達の有無、本文の空／非空、UTF-8デコード結果、JSON解析結果、`error`オブジェクト／その他のJSON／JSONとして扱えない本文の分類を出力・台帳記録します。応答は最大`MAX_ERROR_BODY_BYTES`バイトと上限判定用の1バイトだけを読み取ります。サイズは全体サイズの確定値ではなく観測したバイト数で、上限を超えた場合は`response_body_size_capped=true`となり、途中までのJSON解析は行いません。

`判定不能`はエラー原因を確定できないことを示し、HTTPステータスや本文形式の診断分類とは別です。安全形式検査を通過した`error.type`、`error.code`、`error.param`、request IDのみを値として扱います。request IDはヘッダー有無と安全形式検査結果も記録します。Content-Typeの値そのもの、その他のヘッダー値、エラーメッセージ、応答本文、認証情報、リクエスト本文は出力・保存しません。診断情報は応答元がOpenAIか中継機器かを断定せず、過去のMM-AI-01応答本文や原因を復元するものでもありません。

HTTPエラー、通信結果不明、または応答解析失敗の後は自動再送信しません。`unknown_spend=true`と暫定確保額を維持し、Usage照合と承認された回復条件を満たすまで送信を停止します。今回の診断機能の追加では過去の失敗記録を書き換えません。

回復照合は失敗記録を上書きせず、`reconciliation_events`に追記します。失敗日時から24時間以上経過した最初のUsage確認と、さらに後の別時点での確認が必要です。照合間のUsage表示額が変わった場合、または個別リクエスト費用を根拠付きで帰属できない場合は停止を維持します。停止解除には、直近10分以内の2回目確認、正確な個別費用と非秘密の根拠参照、確認後のユーザー明示承認日時が必要です。照合・回復は完全オフラインで、解除は再測定の承認を意味しません。

実際に管理画面で確認した値を用いる前に、次のコマンドの引数を読み直してください。以下は書式例であり、この文書の例をそのまま実行しないでください。古い台帳を照合する場合は失敗時刻を明示し、ローカル台帳の状態を確認します。

```powershell
python eval_runner.py --reconcile-check --fixture-id MM-AI-01 --attempt-kind initial --failure-at-utc '<実際の失敗UTC時刻>' --checked-at-utc '<24時間経過後の確認UTC時刻>' --platform-mtd-usd '<Usage表示額>'
python eval_runner.py --release-unknown-spend --fixture-id MM-AI-01 --attempt-kind initial --failure-at-utc '<実際の失敗UTC時刻>' --recovery-approved-at-utc '<明示承認UTC時刻>' --confirmed-request-cost-usd '<個別帰属を確認した正確な額>' --attribution-reference '<秘密を含まない根拠参照>'
```

回復コマンドはAPIキー・Project IDを読み取らず、Responses APIを呼びません。Usageの2回目確認は、1回目より後に別コマンドで追記します。表示額の変化、未確定費用、欠落した根拠、未承認、時刻条件不足、台帳不整合があれば解除されません。現在残る失敗記録に記録日時がない場合、回復時刻は既存記録へ書き戻さず、操作者が根拠をもって与えた失敗日時を照合イベントへ記録します。

個別費用を帰属できない場合は、2回のUsage確認後に`--record-unattributed-hold`で照合上の限界を追記できます。この操作は`unknown_spend=true`と暫定確保額を維持し、送信停止を解除しません。

## データ保護・結果の解釈

### DEC-196正式評価ラウンド DEC196-R2

`DEC196-R2`は、旧結果を再利用せず固定12資料すべてを新しい`initial-01`として評価する独立ラウンドです。各資料の成功・失敗・応答不明を含め、ラウンド内の同じ資料を二度送信できません。結果は`.results/rounds/DEC196-R2/`以下へ保存し、`round.json`にモデル、試行区分、プロンプト／スキーマ版、manifestとgolden answerのSHA-256、作成日時を記録します。条件が合わない既存メタデータや結果ファイルは上書きしません。

例として1資料を明示して実行する形は次のとおりです。これは説明用で、送信の承認や今回の実行指示ではありません。実送信には別途ユーザー承認、unknown spendの解消、最新Usage確認、プロジェクト上限・モデルアクセス確認が必要です。

```powershell
python eval_runner.py --execute --round-id DEC196-R2 --fixture-id MM-AI-01 --attempt-kind initial --platform-mtd-usd '<直近のUsage表示額>' --usage-checked-at '<実際の確認UTC時刻>' --budget-hard-limit-verified --model-access-verified
```

ラウンド内は各資料のinitial 1回までで、過去ラウンドの同一モデル・資料のinitial/retryと合わせた総試行上限3回を維持します。全体48リクエスト上限、$3警告、$4ローカル停止、$5プロジェクト上限、Usage確認時刻、試行履歴、費用台帳、限定例外カウンターは全ラウンドで共通です。ラウンドIDによって上限や履歴はリセットされません。`unknown_spend=true`の場合は通常ゲートが送信を拒否し、R2では限定例外フラグも使用できません。

ラウンドをオフライン集計するコマンドは次のとおりです。

```powershell
python eval_runner.py --summarize --round-id DEC196-R2 --attempt-kind initial --summary-attempt-number 1
```

正式集計はR2の保存結果だけを読み、過去結果・別ラウンド・DEC-198障害回復後参考評価とは混ぜません。12資料がそろう前、失敗・欠落・重複・モデル不一致がある場合は`判定不能`となり、合格扱いの集計ファイルは保存しません。重大誤生成候補に人の判定が残っている場合も正式合否を保存しません。12資料の結果が完了し、人の判定が確定した後も、採点基準はDEC-196の既存条件を使います。Structured OutputスキーマやB-1の`meal_type=None`候補契約はこのラウンドで変更しません。

旧ラウンドIDなしの結果読込とDEC-198参考評価は従来の保存場所・選択条件で維持されます。R2の保存先は`.results/rounds/DEC196-R2/results/`、最終集計先は`.results/rounds/DEC196-R2/summary-gpt-6-luna-initial-01.json`です。途中の未完了・人の判定待ちの集計は表示だけで、最終集計ファイルへ保存しません。

Responses APIへ送るのは合成した架空資料だけです。要求には`store=false`を設定しますが、これは不正利用監視等の保持を一切なくす設定とは異なります。APIプラットフォーム側のデータコントロールを確認し、保持条件を把握した上で評価してください。APIキー、原本バイト列、API応答全文は通常ログや結果JSONへ保存しません。結果には抽出候補、比較指標、response/request ID、処理時間、トークン数、料金推定を記録します。

実使用量はAPI応答usage、料金は公式単価に基づく推定です。料金推定は請求確定額ではなく、プロジェクト全体のUsage dashboard値と照合します。各資料の項目別一致、未抽出、余分な行、対象日と料理の組合せ誤り、判読不能項目への推測、要確認判定、想定職員修正項目を確認します。上記の数値基準を実測前に固定し、結果を見た後に変更しません。Codexはモデルの優劣・採用を確定しません。

`store=false`でもOpenAIの標準不正利用監視ログでは、別の保持条件が適用される場合があります。`store=false`の意味とデータ保持条件は[Responses APIリファレンス](https://developers.openai.com/api/reference/resources/responses/methods/create)および[データコントロール](https://developers.openai.com/api/docs/guides/your-data?popup=false)を参照してください。プロジェクト上限の挙動は[Projects管理ガイド](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform)で直前に確認してください。
