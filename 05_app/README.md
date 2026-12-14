## 最新実装｜リリース前UI仕上げ正式完了（DEC-232、2026-12-14）

職員・家族ログイン、権限別遷移、A-1〜A-4メニューを実装し、/staff/today/ と /staff/ に配置。活動予定フォームで登録名を表示。関連テスト42件成功。Djangoチェック正常、隔離DBマイグレーション差分なし、JS構文・git diff --check成功。レビュー環境 http://127.0.0.1:8012/ はローカル待受。全アカウント・全ロール・実機・全件回帰は未確認。DB・写真・設定変更なし。


## A-1当日業務画面のビジュアル実績（2026-11-30）

本日の利用者一覧v1.4、利用者別記録v1.3、健康測定v1.5、入浴記録v1.3、食事記録v1.3、活動記録v1.0、活動観察記録v1.0＋氏名表示修正、水分記録v1.0、気づき記録v1.2、写真管理v1.1の基本ビジュアル改善を一巡しました。既存業務処理・権限・データ条件を維持する方針はDEC-214を参照してください。既存報告ではDjango回帰1,076件成功（失敗0・スキップ0）、写真管理v1.1関連36件成功、PH110は16合格・5部分確認です。今回これらのテストを再実行したものではなく、実機・業務機能の残件A1-R01〜R16は未確認です。第30作業単位・Project Aは継続中です。

# Project A 開発環境

## 構成

- Python 3.14.8（Windows仮想環境）
- Django 5.2.19（5.2 LTS）
- psycopg 3.3.8（binary wheel）
- PostgreSQL 17（Docker Compose。2026-11-19の検証サーバーは17.11）
- PostgreSQLの接続先：`127.0.0.1:15432`
- 開発サーバー：`127.0.0.1:8000`

現行アプリには業務モデル、認証、画面、初回セットアップ機能があります。空の専用DBには既存マイグレーションを適用してください。初回セットアップは施設管理者の初期化を行うため、共有DBや既存DBでは実行しないでください。

## 連絡帳本文AI STEP D（DEC-213）

連絡帳AIの通常画面・定時処理は、有料API送信停止を維持します。限定単件確認用の`core`管理コマンド`generate_notebook_ai_once`は、承認済み専用隔離DB、職員の既存連絡帳作成権限、架空利用者・対象日、使い切り承認ID、10分以内のUsage確認、Project ID照合、モデルアクセス・$5 Project上限の確認を要求します。見積り上限は1回$0.05、モデルは`gpt-6-luna`、Responses APIは`store=false`、出力上限800です。共通台帳へ費用予約を先に永続化し、失敗・Usage不明時は再試行しません。

STEP Dは2026-11-24に正式完了しました。T17を含むDjango隔離全件回帰959件、献立AI評価runner72件が成功し、失敗・スキップは0件です。T17ではAPI応答後の費用記録保存失敗時に下書きを保存せず、送信前予約・暫定確保額・承認消費を保持し、同一承認の再送を拒否することを確認しました。R-D03の対象テストは2026-11-21 03:00 UTC（同日12:00 JST）に日時を固定し、水分記録・気づき記録の既存期待値を維持しています。業務コード変更はありません。Djangoシステムチェックと`git diff --check`は正常です。`makemigrations --check --dry-run`はNo changes detectedですが、未作成の使い捨てDBへの接続警告がありました。

2026-11-24のSTEP D時点では実API送信・実費用台帳更新・限定実行承認枠の消費・未知支出解除は未実施でした。STEP F単件実行後は要求履歴6件、未知支出3件、暫定確保額$0.068178、`unknown_spend=true`と通常送信停止を維持します。STEP E・Fの単件承認は消費済みで、通常送信停止を維持します。

## 初回準備

PowerShellでリポジトリ内の`05_app\backend`へ移動します。

```powershell
Set-Location 'C:\Project A\05_app\backend'
$PythonExe = Join-Path $env:LOCALAPPDATA 'Python\pythoncore-3.14-64\python.exe'
& $PythonExe --version
& $PythonExe -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

`$PythonExe`のパスはインストール方法により異なる場合があります。`--version`が`Python 3.14.8`以外を示す場合は、実際のPython 3.14.8実行ファイルのパスを指定してください。`requirements.txt`がDjango・psycopg・Pillowのバージョンを固定します。

ローカル秘密情報ファイルを一度だけ生成します。実値は表示されず、`05_app/.env`に保存されます。このファイルはGit除外対象です。

```powershell
$code = @'
from pathlib import Path
import secrets
path = Path(r"C:\Project A\05_app\.env")
if path.exists():
    raise SystemExit("05_app/.env already exists; keep the existing credentials.")
path.write_text(
    "DJANGO_SECRET_KEY=" + secrets.token_urlsafe(50) + "\n"
    + "PROJECT_A_DB_PASSWORD=" + secrets.token_urlsafe(32) + "\n",
    encoding="ascii",
)
'@
& '.\.venv\Scripts\python.exe' -c $code
```

秘密情報を紛失した場合、DBボリュームが残ったままDBパスワードだけを再生成すると接続できません。開発DBの再初期化が必要なときは、既存データへの影響を確認してから対応してください。

## PostgreSQLの起動・確認

```powershell
Set-Location 'C:\Project A\05_app\database'
docker compose --env-file ..\.env ps
docker compose --env-file ..\.env exec -T postgres psql -U project_a_dev -d project_a_dev -Atc "SELECT version();"
docker compose --env-file ..\.env exec postgres pg_isready -U project_a_dev -d project_a_dev
```

Composeプロジェクト名は`project-a-dev`、DBサービスは`postgres`です。ホスト側15432番ポートを127.0.0.1だけに公開し、名前付きボリューム`project-a-dev_postgres_data`を使います。既存コンテナが稼働中なら`up`を実行せず、そのまま利用します。`ps`に稼働中の`postgres`がない場合だけ、次で起動します。

```powershell
docker compose --env-file ..\.env up -d --wait
```

この手順のためだけに自分で起動し、他の利用者がいない場合に限り停止できます。

```powershell
# この手順のためだけに自分で起動し、他の利用者がいない場合に限ります。
docker compose --env-file ..\.env stop postgres
```

`down -v`は実行しないでください。以下の再現確認では既存DBを使わず、同じPostgreSQLサーバー内に一意名の専用DBを作成します。Djangoの`PROJECT_A_DB_NAME`はプロセス環境変数で指定し、秘密情報は表示しません。

## 隔離DBでの環境再現確認

開発DB・デモDB・既存テストDBを初期化せず、空の専用DBを一意名で作成してマイグレーションします。以下はPowerShellの同じセッションで実行してください。Docker ComposeのPostgreSQLがすでに稼働している場合は再起動せず、そのまま利用します。

```powershell
Set-Location 'C:\Project A\05_app\database'
# `ps`でpostgresが稼働中でなければ起動し、稼働中なら再利用します。
# docker compose --env-file ..\.env up -d --wait
$env:PROJECT_A_DB_NAME = 'project_a_verify_' + [guid]::NewGuid().ToString('N')
$dbExists = docker compose --env-file ..\.env exec -T postgres psql -U project_a_dev -d project_a_dev -Atc "SELECT 1 FROM pg_database WHERE datname = '$env:PROJECT_A_DB_NAME'"
if ($LASTEXITCODE -ne 0 -or $dbExists) { throw '専用DB名を安全に確認できません。処理を中止してください。' }
docker compose --env-file ..\.env exec -T postgres createdb -U project_a_dev --owner project_a_dev $env:PROJECT_A_DB_NAME
if ($LASTEXITCODE -ne 0) { throw '専用DBを作成できません。' }

Set-Location 'C:\Project A\05_app\backend'
.\.venv\Scripts\python.exe manage.py migrate --noinput
if ($LASTEXITCODE -ne 0) { throw 'マイグレーションが失敗しました。' }
.\.venv\Scripts\python.exe manage.py check
if ($LASTEXITCODE -ne 0) { throw 'Djangoシステムチェックが失敗しました。' }
.\.venv\Scripts\python.exe manage.py shell -c "from django.db import connection; cursor = connection.cursor(); cursor.execute('SELECT current_database(), current_setting(\'server_version\'), 1'); print('|'.join(map(str, cursor.fetchone())))"
```

最後の出力で専用DB名、PostgreSQLバージョン、接続確認値`1`を確認します。`PROJECT_A_DB_NAME`は現在のPowerShellプロセスだけに設定され、`.env`やGit管理ファイルには書き込みません。この手動環境確認用DB名はテスト実行に流用しません。テストは毎回、未作成の新しい元DB名と`test_`付きテストDB名を割り当て、両方の不存在を確認して実行します。

## 開発サーバーと基本動作

隔離DBを指定した同じPowerShellで起動します。別のPowerShellからログイン画面を確認します。

```powershell
Set-Location 'C:\Project A\05_app\backend'
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

```powershell
$response = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/staff/login/'
"HTTP $($response.StatusCode); login field present: $($response.Content.Contains('username'))"
```

`HTTP 200`とログインフォームの表示を確認したら、サーバーを起動したPowerShellで`Ctrl+C`を押して停止します。`8000`番ポートが使用中なら、既存プロセスを終了せず原因を確認してください。

## 安全なDjangoテスト実行

各テスト実行で新しい`project_a_verify_<32桁UUID>`を使用します。元DBは事前作成せず、Djangoが`test_<元DB名>`をテスト専用DBとして作成・破棄します。以下の事前照合とプログラム側の`SafeDiscoverRunner`の両方が必要です。衝突・接続確認失敗・テスト異常終了後にDBが残った場合は停止し、既存DBを削除・再利用しません。

```powershell
Set-Location 'C:\Project A\05_app\database'
$env:PROJECT_A_DB_NAME = 'project_a_verify_' + [guid]::NewGuid().ToString('N')
$testDbName = 'test_' + $env:PROJECT_A_DB_NAME
$existingNames = docker compose --env-file ..\.env exec -T postgres psql -U project_a_dev -d project_a_dev -Atc "SELECT datname FROM pg_catalog.pg_database WHERE datname IN ('$env:PROJECT_A_DB_NAME', '$testDbName')"
if ($LASTEXITCODE -ne 0 -or $existingNames) { throw '元DB名またはテストDB名を確認できません。実行を中止してください。' }

Set-Location 'C:\Project A\05_app\backend'
.\.venv\Scripts\python.exe manage.py test core.tests.FacilityUserManagementFlowTests.test_list_search_and_state_filters_use_derived_status --noinput
$testExitCode = $LASTEXITCODE

Set-Location 'C:\Project A\05_app\database'
$remainingNames = docker compose --env-file ..\.env exec -T postgres psql -U project_a_dev -d project_a_dev -Atc "SELECT datname FROM pg_catalog.pg_database WHERE datname IN ('$env:PROJECT_A_DB_NAME', '$testDbName')"
if ($LASTEXITCODE -ne 0) { throw 'テスト後のDB状態を確認できません。削除せず調査してください。' }
if ($remainingNames) { throw 'DBが残っています。自動削除せず、名前と所有者を確認してください。' }
if ($testExitCode -ne 0) { throw 'テストが失敗しました。次回は新しいUUID名を使ってください。' }
Remove-Item Env:PROJECT_A_DB_NAME
```

`--noinput`を指定しても独自ランナーが自動削除を無効化し、作成直前の競合時は拒否して停止します。`--keepdb`、並列テスト（`--parallel`が2以上）、`--testrunner`は拒否されます。テストが異常終了しDBが残った場合、次回実行は衝突で停止します。残存DBは自動削除せず、所有者・内容を確認してから別途扱います。

## 停止・後片付け

開発サーバーを停止してから、今回作成した専用DBだけを削除します。変数が指定パターンに合わない、またはDB所有者を確認できない場合は削除せず中止してください。共有サービスは停止しません。

```powershell
if ($env:PROJECT_A_DB_NAME -notmatch '^project_a_verify_[0-9a-f]{32}$') { throw '専用DB名を確認できません。削除を中止します。' }
Set-Location 'C:\Project A\05_app\database'
$dbOwner = docker compose --env-file ..\.env exec -T postgres psql -U project_a_dev -d project_a_dev -Atc "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = '$env:PROJECT_A_DB_NAME'"
if ($LASTEXITCODE -ne 0 -or $dbOwner.Trim() -ne 'project_a_dev') { throw 'DB所有者を確認できません。削除を中止してください。' }
docker compose --env-file ..\.env exec -T postgres dropdb -U project_a_dev --if-exists $env:PROJECT_A_DB_NAME
if ($LASTEXITCODE -ne 0) { throw '専用DBを削除できません。' }
Remove-Item Env:PROJECT_A_DB_NAME
```

ここで削除するのは手順内で作成した`project_a_verify_<一意ID>`だけです。`project_a_dev`、`project_a_demo`、既存テストDB、Docker名前付きボリュームには触れません。`docker compose down -v`は実行しないでください。

## 2026-11-19の再現確認結果

- Python 3.14.8、Django 5.2.19、psycopg 3.3.8、PostgreSQL 17.11を確認。
- 一意名の隔離DBに既存マイグレーションを適用し、DjangoシステムチェックとDB接続を確認。
- `/staff/login/`がHTTP 200でログインフォームを返すことを確認。
- 模擬データを使う上記の既存テスト1件が成功。
- 確認後、専用DBを削除。開発・デモ・既存テストDB、Dockerボリュームは変更していない。
- Composeサービスは作業開始時点ですでに稼働していたため、起動・停止・再起動は行っていない。クリーンな端末からのDocker初回起動は未検証。

## 第23作業単位23-2 連絡帳定時処理

定時処理は`core`のDjango管理コマンドで実行します。Windowsタスクスケジューラを使用する場合は、アプリ用の承認済み実行アカウント、作業ディレクトリ`C:\Project A\05_app\backend`、この仮想環境のPythonを指定し、1分ごとに次を起動します。

```powershell
Set-Location 'C:\Project A\05_app\backend'
.\.venv\Scripts\python.exe manage.py run_notebook_automation
```

コマンドはNo.32 `NOTEBOOK_AUTOMATION_TIMES`のAsia/Tokyo時刻を確認し、該当する分の生成または公開処理を行います。時刻設定はA-4「連絡帳・公開設定」(`/staff/settings/notebook-public/`)の「連絡帳の自動処理時刻」セクションで、`NOTEBOOK_SYSTEM_SETTING`の管理権限を持つ職員が明示保存します。施設運営設定(`/staff/settings/facility-operation/`)とは別画面・別機能権限です。初回設定・変更は翌日適用です。時刻未設定、設定時刻を過ぎた起動、開始記録済みの処理は実行・再試行しません。実行結果はNo.30と連絡帳・公開設定画面の最新結果表示で確認します。

同画面の第2セクション「日中記録の公開初期値」は後続工程対応の案内だけを表示し、設定機能はありません。

このリポジトリ変更ではWindowsタスクを登録・有効化していません。タスクスケジューラの実行アカウントは運用環境で別途確定してください。管理コマンドは外部APIを必要とする生成処理を呼びます。23-1のAPI利用権限は未検証であり、本指示の隔離テストはAPIをモックしています。実API通信は行っていません。

## 依存パッケージのバージョン

直接依存は`backend/requirements.txt`に固定しています。導入済みバージョンや推移依存は、仮想環境内で確認できます。

```powershell
.\.venv\Scripts\python.exe -m pip freeze
```

## 非公開写真保存

写真ファイルは`backend/private_photos/`に保存し、Git管理対象外です。配置先を変更する場合は`PROJECT_A_PRIVATE_PHOTO_ROOT`環境変数で非公開の専用領域を指定します。Djangoの`MEDIA_URL`等による直接配信は設定せず、職員認証と`PHOTO_MANAGE`閲覧権限を確認する写真取得URLだけを使用します。

開発時の画像確認は職員アカウントでサインインし、A-1の［写真］または職員ページの［写真管理］から行います。例外削除後の物理ファイル消去方法・時期は未確定のため、DB参照が削除されても画像ファイルは非公開保存領域に残る場合があります。

## 29-2 模擬SMTPによる認証情報メール発行検証

認証情報発行テストは、上記「安全なDjangoテスト実行」の手順で毎回新しいUUID名を設定し、テストDBを作成して実行します。29-1の手動環境確認用DB名は流用しません。以下のテストクラスは、職員向け発行ではDjangoのメモリ内メールバックエンド、家族・本人向け発行では`send_mail`のモックを使用します。テスト用の架空アドレス（`example.test`等）だけを使い、実SMTP接続・外部送信は行いません。

上記「安全なDjangoテスト実行」ブロックの`manage.py test`行に、次の3ラベルを指定してください。

- `core.tests.CredentialIssuanceTests`
- `core.tests.CredentialIssuanceConcurrencyTests`
- `core.test_family_accounts.FamilyCredentialIssuanceTests`

今回の検証では26件が成功しました。職員向け18件と並行発行1件、家族・本人向け7件です。正常送信時は1回の受付後に限り認証を一時有効化し、発行IDでNo.29とNo.30の記録を照合します。一時認証の有効期限は168時間です。送信タイムアウト／結果不明、送信前のログ失敗、送信後のDB・監査失敗、送信先欠落、再発行、同時発行を既存テストで確認し、失敗時に認証を有効化しないことと自動再送しないことを検証しました。職員向けテストでは平文一時パスワードやメール本文の情報が監査記録に含まれないことも確認します。

メール本文はテストプロセスのメモリ内送信箱で一時的に扱われますが、成果物やログとして保存しません。実SMTPのTLS接続、認証、配信到達性、SMTP応答後にDB失効を確定できない障害の実環境動作は未検証です。通常のDjango設定は環境変数によるSMTPバックエンドのままなので、これらの限定テスト以外を実行するときは別途、外部送信を無効化した試験設定を確認してください。

## 29-3 バックアップ・復元の隔離試験

本試験はPostgreSQLと写真ファイルのバックアップ・復元経路を、小規模な架空データで確認するものです。NFR-19・20・24およびDEC-102の要求・目標を変更せず、本番向けの恒久方式を決定するものではありません。

### 保護条件と試験手順

- 既存のPostgreSQL 17 Composeサービスを使用し、開発・デモ・既存テストDBやDockerボリュームには触れません。DB名は試験ごとに一意にし、作成前に不存在と所有者を確認します。バックアップ元・復元先は別々の空の隔離DBです。
- 写真保存先は`PROJECT_A_PRIVATE_PHOTO_ROOT`で、既存`backend/private_photos/`とは異なる専用一時フォルダに設定します。実在利用者情報・写真は使用しません。
- 元DBへ既存マイグレーションを適用し、架空の職員・利用者・写真および写真利用者関連を各1件作成します。写真ファイルは合成PNGです。
- PostgreSQLはカスタム形式で`pg_dump --format=custom --no-owner --no-privileges`を実行し、ダンプを試験専用の一時バックアップ領域へコピーします。復元先DBが空であることを確認後、`pg_restore --no-owner --no-privileges --dbname=<隔離復元DB>`で復元します。
- 写真フォルダは別の一時バックアップフォルダへ再帰コピーし、そこから別の復元フォルダへコピーします。DBに復元された`Photo.file_reference`を復元先の写真保存ルートに結合し、ファイルの存在、サイズ、SHA-256を確認します。
- DBについては公開テーブル数、適用マイグレーション数、最新coreマイグレーション、対象モデル件数、職員識別子、写真参照名と写真・利用者の関連を元DBと復元DBで照合します。

### 2026-11-19の試験結果

- 元DB・復元DBは`project_a_29_3_src_f60d496f80f04f6d9f2fe2bcdf012a31`と`project_a_29_3_restore_f60d496f80f04f6d9f2fe2bcdf012a31`。両DBは使用後に削除しました。
- 元DBと復元DBで公開テーブル37、マイグレーション24（最新coreは`0023_contact_messages`）、SystemUser・FacilityUser・Photo・PhotoFacilityUserRelation各1件を確認しました。架空職員識別子、写真ファイル参照名、利用者関連IDも一致し、写真参照先のファイルが復元フォルダに存在しました。
- 合成PNGは76 bytes。元・バックアップ・復元後のSHA-256はすべて`702AAB05E5E9E048574E489057F3E20AD0CE2CF1572CAC4B1A9CDBD1AF5086A0`。
- 小規模試験での参考時間はpg_dump約457 ms、pg_restore約1,842 ms。DBダンプのSHA-256は`6C30E35B294D0EAA40C61411F9EA598C2120732EAF862A4E0F15606F1DD3602C`。これらの時間はRTO/RPO達成の根拠ではありません。
- 2つの隔離DB、写真元・バックアップ・復元フォルダ、DBダンプをすべて削除しました。開発・デモ・既存テストDB、既存写真保存領域、Dockerボリュームは維持しました。

### 本番運用へ残る事項

本試験は合成データ1件の手動バックアップ・復元に限ります。日次自動実行、30日保持、稼働環境と分離した保護領域、暗号化・アクセス制御、実運用データ量、追加保護の実行間隔は未検証です。RPO30分以内・通常業務時間帯RTO4時間以内は設計目標のままです。本試験の時間・成功結果を本番目標達成とみなしません。29-3は2026-11-19にユーザー承認・DEC-205により正式完了しました。

## 29-4 運用・障害対応手順（机上確認用）

この節はDEC-102、NFR-06・07の既存の障害時運用を確認するための手順です。実環境での自動監視・復旧機能、連絡先、担当者の個人名、夜間・休日の具体的な対応を確定するものではありません。

### 障害の発見・報告

1. 障害は既存設計上の自動監視または職員報告から把握します。自動監視の実装・稼働は未検証です。
2. 職員は障害を認識したら施設責任者と保守担当者へ連絡します。発生日時、確認した現象、影響する業務・画面、最後に正常動作を確認した時点を分かる範囲で伝えます。原因や影響範囲を推測で確定しません。

### 障害中の代替運用・参照情報

- 健康・入浴・食事等の日中記録は紙の記録票に記入し、緊急の家族連絡は電話で行います。
- 参照情報は既存介護システムを第一候補、施設管理の緊急参照用紙資料を第二候補とします。既存介護システムが本システム障害中に独立稼働できるかは未確認です。
- 利用者情報と紙記録は業務上必要な職員に限って扱い、安全に保管します。実在利用者のサンプル情報をこの手順書へ記載しません。

### 緊急参照用紙資料の管理

- 必要最小限の利用者識別情報、身体・認知面、健康・介助上の注意、主な連絡先を記載対象とします。
- 施設業務責任者の管理下で指定職員が更新し、月1回最新性を確認します。更新日・担当者を記録します。
- 旧版を回収して適切に処理し、現行版は施錠等で安全に保管し、業務上必要な職員だけが閲覧できるようにします。
- 用紙様式、実際の保管場所、作成担当者・閲覧対象者の具体名は未確定です。新しいシステム権限ロールや自動印刷は追加しません。

### 復旧確認と紙記録の照合

1. 保守担当者が技術状態と利用可能な機能範囲を確認します。原因や復旧状態を確認できない場合、復旧成功と扱わず確認を続けます。
2. DB・写真ファイルの復元が必要な場合、29-3の隔離試験結果は参考にできますが、本番DBの復元先、上書き許可、実運用の復旧手順を定めるものではありません。本番相当データの復旧操作は、この試験記録だけを根拠に実施しません。
3. 復旧後、障害期間の紙記録と既存電子データを照合します。登録済み記録を再登録せず、未登録分だけを入力し、重複・欠落を確認します。紙記録や確認可能な根拠がない値は推測補完しません。
4. 記録の確認・公開、連絡帳・家族連絡等は既存の権限、確認、公開条件を維持します。RPO30分以内・通常業務時間帯RTO4時間以内は設計目標であり、達成を保証しません。

### 役割

現場職員は障害報告・紙記録・利用者対応、施設責任者は影響把握・代替運用管理、保守担当者は技術状態・復旧状況確認、記録照合担当は紙記録と電子データの照合を担います。実際の担当者・連絡先、夜間・休日の連絡体制は未確定であり、この文書では氏名や連絡先を補っていません。

### 2026-11-19の架空シナリオ机上確認

**シナリオ：** 通常業務中にProject Aへ接続できなくなり、職員が日中記録を入力できません。障害中、架空利用者の健康・食事記録が紙に記録され、その後アプリが復旧した想定です。実システムの停止・再起動、現場訓練、実利用者への連絡は行っていません。

| 確認項目 | 机上確認結果 |
|---|---|
| 職員から施設責任者・保守担当者への障害報告 | 手順あり。実連絡先・当番体制は未確認 |
| 紙記録票への切替 | 健康・食事等の代替記録を記載 |
| 緊急の家族連絡 | 電話で対応する既存条件を記載 |
| 参照情報の優先順位 | 既存介護システム、次に緊急参照用紙資料。独立稼働は未確認 |
| 復旧後の紙・電子記録照合 | 既存データ確認後、未登録分だけ入力する手順あり |
| 登録済み記録の二重入力防止 | 対象日・既存記録を照合してから入力する手順あり |
| 根拠のない情報の補完防止 | 推測補完しない条件を記載 |
| 原因不明・復旧確認不能時 | 成功扱いにせず、保守担当者と施設責任者へ確認を継続。詳細連絡経路は未確定 |

**机上確認の結論：** 文書上、障害報告から代替記録、復旧確認、紙・電子記録の照合までの流れを説明できます。実環境の監視・連絡・システム復旧、担当者と連絡先、夜間・休日対応、既存介護システムの独立稼働は未検証です。29-4の正式完了と第29作業単位全体の完了は、ユーザー承認まで保留します。


STEP E単件生成コマンドの許可DB名は `project_a_synthetic_notebook_ai_test_20261124_r1`。DB名の一致だけでは送信できず、実送信には別途承認と費用・権限条件の確認が必要。

2026-11-24時点の記録：専用DBをC側正式パッケージから復元し内蔵整合性確認に合格。写真領域は `C:\Project A Data\synthetic-work\notebook-ai-test-20261124-r1`。候補は職員ID 2・利用者ID 1・2026-11-07であり、実送信は当時別途承認待ち。


2026-11-24、STEP EのE-07〜E-11として連絡帳AIの専用HTTP openerにリダイレクト禁止を追加。模擬トランスポートで200・301・302・303・307・308・304、同一／別ホストへの転送拒否、例外・出力の秘匿、一時費用台帳の未知支出・予約・承認消費保持と再送拒否を確認。関連30件、Django隔離全件962件成功（失敗0・スキップ0）。候補は職員ID 2、利用者ID 1、2026-11-07、食事1件、入力見積り3268トークン・出力上限800・0.000727 USD。実API送信・実台帳更新・実承認消費なし。STEP Eの正式完了と実送信は未承認。献立AIのリダイレクト対策は献立AI再開前の確認事項。


2026-11-25、DEC-213の連絡帳本文AI実API単件検証（承認ID `NB-AI-20261125-01`）は設計レビュー合格・ユーザー正式承認によりSTEP Eを正式完了。架空利用者1名・1日につきAPI要求1回・再送0回、連絡帳ID 13を非公開下書き保存し、職員ID 2のNo.26登録監査を確認。事前入力見積り3,268トークン、事前費用0.000727 USD、台帳記録上の実績費用0.000042 USD。実測入力・出力・キャッシュトークン数は未保存で事後再計算できず、最終請求額は未照合。保存機能は将来改善候補。台帳は要求5件、未知支出3件、限定例外2件、既存暫定確保額0.068178 USD、`unknown_spend=true`を維持し、通常有料API送信停止は継続。STEP E完了時点では複数種類記録の生成品質、通常画面からの実API生成、定時自動生成・自動公開、献立AIリダイレクト対策、FR-48・49の実AI読取、DEC-196正式評価、FR-21・22スマートフォン実機検証、実施設本番運用は未検証・未完了。第30作業単位全体とProject A全体は未完了。


2026-11-25、STEP Fの複数記録による実API単件検証は総合評価合格・限定完了。6種類の記録を抽出し本文には5種類を反映したが、水分600mLが欠落したためF-03情報網羅性は不合格のまま改善課題とする。83.3％は記録種類の反映率であり総合精度ではない。F-01・02・04〜07は合格、F-08は運用確認範囲で合格。承認ID `NB-AI-20261125-02` のAPI要求1回・再送0回でSTEP F専用DBの連絡帳ID 13を非公開下書き保存し、No.26登録監査を確認。台帳上の実績費用は0.000088 USD（STEP Eは0.000042 USD、合計0.000130 USDで未知支出や最終請求額を含まない）。要求6件・未知支出3件・限定例外2件・既存暫定確保額0.068178 USD・`unknown_spend=true`と通常有料API送信停止を維持。Django隔離全件975件・関連43件・献立AIオフライン72件成功。実測トークン数・ネットワーク送信時刻・最終請求額は未確認。通常画面からの実API生成、定時自動生成・自動公開の実環境動作、献立AIリダイレクト対策、FR-48・49の実AI読取、DEC-196正式評価、FR-21・22スマートフォン実機検証、実施設本番運用は未検証・未完了。第30作業単位全体・Project A全体は未完了。
