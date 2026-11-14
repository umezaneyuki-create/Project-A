# Project A 開発環境

## 構成

- Python 3.14.8（Windows仮想環境）
- Django 5.2 LTS
- psycopg 3（binary wheel）
- PostgreSQL 17（Docker Compose）
- PostgreSQLの接続先：`127.0.0.1:15432`
- 開発サーバー：`127.0.0.1:8000`

この初期構成には業務モデル、認証、管理者アカウント、画面を含みません。初回マイグレーションは行わないでください。

## 初回準備

PowerShellでリポジトリ内の`05_app\backend`へ移動します。

```powershell
Set-Location 'C:\Project A\05_app\backend'
& 'C:\Users\Lenovo\AppData\Local\Python\pythoncore-3.14-64\python.exe' -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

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

## PostgreSQLの起動・確認・停止

```powershell
Set-Location 'C:\Project A\05_app\database'
docker compose --env-file ..\.env up -d --wait
docker compose --env-file ..\.env ps
docker compose --env-file ..\.env exec postgres pg_isready -U project_a_dev -d project_a_dev
```

停止する場合は同じディレクトリから実行します。名前付きボリュームを保持するため、`down -v`は実行しないでください。

```powershell
docker compose --env-file ..\.env down
```

Composeプロジェクト名は`project-a-dev`、DBサービスは`postgres`です。ホスト側15432番ポートを127.0.0.1だけに公開します。

## Djangoの確認・起動

```powershell
Set-Location 'C:\Project A\05_app\backend'
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py shell -c "from django.db import connection; cursor = connection.cursor(); cursor.execute('SELECT 1'); print(cursor.fetchone()[0])"
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

別のPowerShellでHTTP応答を確認します。

```powershell
Invoke-WebRequest -Uri 'http://127.0.0.1:8000/' -SkipHttpErrorCheck | Select-Object -ExpandProperty StatusCode
```

ルートURLにはまだ画面がないため404でもサーバー起動は成功です。開発サーバーは前のPowerShellで`Ctrl+C`を押して停止します。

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
