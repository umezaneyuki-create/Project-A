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

## 依存パッケージのバージョン

直接依存は`backend/requirements.txt`に固定しています。導入済みバージョンや推移依存は、仮想環境内で確認できます。

```powershell
.\.venv\Scripts\python.exe -m pip freeze
```
