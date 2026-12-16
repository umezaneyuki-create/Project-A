# Project A｜現在のフォルダ・ファイル構成

更新日：2026-12-15（公開デモ構成追記）
対象：`C:\Project A\` のローカル正本

## 公開デモ専用構成（DEC-237）

`05_app/backend/core/public_demo/` 配下に Dockerfile、Dockerfile.dockerignore、requirements-public.txt（Linuxビルド）、cloud.py、cloud_gate.py、launch.py（読取専用起動）、check_cloud.py、tour_check.cjs（限定検証）、[DEPLOY.md](05_app/backend/core/public_demo/DEPLOY.md)（移行手順）を配置。秘密、写真、バックアップはリポジトリ外。

この図は、設計チームが現行の成果物と実装位置を把握しやすいように、主要ファイルを用途別に示したものです。`99_chat-archive/`内の個別ファイルは履歴資料のため、一覧を圧縮して表示しています。

```text
C:\Project A\
├── README.md                         # プロジェクト概要・確定状態・工程進捗・次工程
├── PROJECT_STRUCTURE.md              # この構成図
├── DECISIONS.md                      # 設計判断の正本（DEC-001以降）
├── CHANGELOG.md                      # 変更履歴
├── IMPLEMENTATION_ROADMAP.md         # 実装順序・完了条件・脱線防止ルールの正本
├── .gitignore                        # Git除外設定
│
├── 00_master/                        # 要件情報のマスター正本
│   ├── Project-A_master.xlsx         # BR・FR・NFR・DR等のマスターExcel
│   └── Project-A/
│       └── PROJECT_INSTRUCTIONS.md   # ChatGPT・Codex共通作業ルールの正本
│
├── 01_requirements/                  # 要件定義とトレーサビリティ
│   ├── 01_scope.md                   # プロジェクト範囲
│   ├── 02_as-is_to-be.md             # 現状・あるべき業務
│   ├── 03_BR.md                      # 業務要件
│   ├── 04_FR.md                      # 機能要件
│   ├── 05_NFR.md                     # 非機能要件
│   ├── 06_DR.md                      # データ要件
│   └── traceability.xlsx             # 要件間のトレーサビリティ
│
├── 02_data-model/                    # データモデル設計
│   ├── 01_entities.md                # エンティティ一覧
│   ├── 02_ER.md                      # ER設計
│   ├── 03_attributes.md              # 属性・設計ルール
│   └── data-dictionary.xlsx          # データ辞書
│
├── 03_ui/                            # 論理UI設計
│   ├── README.md                     # UI設計の案内
│   └── screen-list.md                # 画面一覧
│
├── 05_app/                           # アプリケーション・ローカル実行基盤
│   ├── .gitignore
│   ├── README.md                     # 開発環境の起動・停止・確認手順
│   ├── database/
│   │   └── compose.yaml              # PostgreSQL 17のDocker Compose定義
│   └── backend/                      # Djangoバックエンド（Python仮想環境は除外）
│       ├── manage.py
│       ├── requirements.txt
│       ├── config/                   # Djangoプロジェクト設定
│       │   ├── __init__.py
│       │   ├── asgi.py
│       │   ├── settings.py
│       │   ├── urls.py
│       │   └── wsgi.py
│       └── core/                     # 業務ドメイン基盤
│           ├── __init__.py
│           ├── apps.py
│           ├── forms.py
│           ├── managers.py
│           ├── models.py
│           ├── tests.py
│           ├── test_meal_menu_integration.py # 第20作業単位20-4 T01〜T09統合テスト
│           ├── test_notebook_ai.py # 第23作業単位23-1 AI下書き専用テスト
│           ├── test_notebook_automation.py # 第23作業単位23-2 T01〜T28・画面是正U01〜U12隔離テスト
│           ├── test_notebook_corrections.py # 第23作業単位23-3公開済み訂正専用テスト
│           ├── test_notebook_history.py # 第23作業単位23-4過去連絡帳検索・参照専用テスト
│           ├── test_family_accounts.py # 第24作業単位24-1家族・本人アカウント専用テスト
│           ├── test_family_authentication.py # 第24作業単位24-2ログイン・セッション認証専用テスト
│           ├── test_family_notebooks.py # 第24作業単位24-3家族・本人向け連絡帳閲覧専用テスト
│           ├── views.py
│           ├── photo_storage.py
│           ├── migrations/
│           │   ├── __init__.py
│           │   ├── 0001_initial.py
│           │   ├── 0002_systemlog_functionpermission_operationhistory.py
│           │   ├── 0003_login_attempt_state.py
│           │   ├── 0004_systemsetting_facilitycalendar_and_more.py
│           │   ├── 0005_waterrecord.py
│           │   ├── 0006_health_records.py
│           │   ├── 0007_mealmenusource_mealmenu.py
│           │   ├── 0008_mealrecord.py
│           │   ├── 0009_otherrecord.py
│           │   ├── 0010_activitymaster.py
│           │   ├── 0011_activityplan.py
│           │   ├── 0012_activityrecord.py
│           │   ├── 0013_activityobservationrecord.py
│           │   ├── 0014_photo_and_facility_user_relation.py
│           │   ├── ...（0015〜0021）
│           │   └── 0022_family_fixed_role_name.py # 24-1家族・本人固定ロール制約
│           ├── management/
│           │   ├── __init__.py
│           │   └── commands/
│           │       ├── __init__.py
│           │       ├── run_notebook_automation.py # No.26定時自動処理
│           │       ├── initialize_facility.py
│           │       ├── issue_initial_admin_credentials.py
│           │       └── recover_initial_admin_credentials.py
│           ├── services/
│           │   ├── __init__.py
│           │   ├── activity_master.py
│           │   ├── activity_plans.py
│           │   ├── activity_records.py
│           │   ├── credential_issuance.py
│           │   ├── family_accounts.py # 24-1家族・本人アカウント管理
│           │   ├── family_roles.py # 24-1固定ロール・権限マトリクス
│           │   ├── login_attempts.py
│           │   ├── session_authentication.py
│           │   ├── staff_account_management.py
│           │   ├── facility_user_management.py
│           │   ├── staff_authentication.py # 職員・家族・本人の共通認証バックエンド
│           │   ├── staff_permissions.py
│           │   ├── facility_operations.py
│           │   ├── temporary_password_change.py # 職員・家族・本人の一時パスワード変更
│           │   ├── water_records.py
│           │   ├── health_records.py
│           │   ├── meal_menus.py
│           │   ├── meal_menu_ai_interface.py # AI読取の型と未実装接続口
│           │   ├── meal_records.py
│           │   ├── insight_records.py
│           │   ├── notebooks.py
│           │   ├── notebook_ai.py # 第23作業単位23-1単件AI下書き生成
│           │   ├── notebook_automation.py # 第23作業単位23-2時刻設定・定時処理
│           │   ├── notebook_corrections.py # 第23作業単位23-3公開済み訂正・表示履歴再構成
│           │   └── photos.py
│           └── templates/
│               └── core/
│                   ├── facility_user_list.html
│                   ├── facility_user_detail.html
│                   ├── staff_home.html
│                   ├── staff_account_detail.html
│                   ├── staff_account_list.html
│                   ├── facility_operation_settings.html
│                   ├── notebook_public_settings.html
│                   ├── staff_login.html
│                   ├── family_login.html
│                   ├── family_temporary_password_change.html
│                   ├── family_home.html
│                   ├── family_notebook_detail.html
│                   ├── activity_record_list.html
│                   ├── staff_role_detail.html
│                   ├── staff_role_list.html
│                   ├── water_cup_setting.html
│                   ├── temporary_password_change.html
│                   ├── today_facility_users.html
│                   ├── water_record_list.html
│                   ├── health_measurements.html
│                   ├── meal_menu_list.html
│                   ├── meal_menu_edit.html
│                   ├── meal_record_list.html
│                   ├── meal_record_create_form.html
│                   ├── insight_record_list.html
│                   ├── activity_master_list.html
│                   ├── activity_master_edit.html
│                   ├── activity_master_order.html
│                   ├── activity_plan_calendar.html
│                   ├── photo_list.html
│                   ├── notebook_list.html
│                   ├── notebook_detail.html
│                   ├── notebook_history_search.html
│                   ├── notebook_history_detail.html
│                   ├── family_account_list.html
│                   ├── family_account_new.html
│                   └── family_account_detail.html
│
├── 99_chat-archive/                  # 過去チャット・検討記録（複数のMarkdown）
│   ├── 23〜51_*                      # 要件・データモデル・権限・認証等の作業記録
│   ├── UI設計_*                      # A2〜A4等のUI検討・決定記録
│   └── 属性設計レビューからUI設計引継ぎへ.md
│
├── build_traceability.mjs            # トレーサビリティ関連スクリプト
├── traceability_builder.mjs
├── traceability_verify.mjs
├── README_preview.png                # Excel等から出力されたプレビュー画像
├── Requirements_preview.png
├── Links_preview.png
├── Coverage_preview.png
└── Checks_preview.png
```

## 構成の読み方

第23作業単位23-4「職員向け検索・過去履歴」は2026-11-14に設計レビュー合格・正式完了承認済み（DEC-172）です。H01〜H12確認、専用10件・PostgreSQL隔離全件回帰634件成功（失敗0件・スキップ0件）、Chrome V01〜V03合格、No.26・27・29の前後比較一致、検証環境の後片付けを確認しました。23-1〜23-4の各区分および第23作業単位全体は2026-11-14に正式完了（DEC-173）です。24-1は家族・本人アカウント管理を実装・隔離検証済み（初回653件成功、追加2件を含む最終655件成功、DEC-174）で、2026-11-14に設計レビュー合格・ユーザー正式完了承認済みです。24-2は2026-11-14に設計レビュー合格・ユーザー正式完了承認済み（DEC-175、専用12件を含む全件667件成功）です。既存テストDB`test_project_a_dev`は0022一時適用後に0021へ復旧し、新制約なし・旧制約ありを確認しました。0022にデータ行書換え処理はありませんが、適用前後の全データ比較は未実施です。24-3は2026-11-14設計レビュー合格・ユーザー正式完了承認済み（DEC-176、専用33件・隔離全件回帰700件成功）。実ブラウザー・スマートフォン実機確認と`test_family_authentication.py`差分確認は24-4へ引継ぎ。マイグレーション履歴照会時の接続警告あり。24-4および25は未着手です。Chromeポップアップ設定の復元確認は未確認です。Project A全体は未完了です。

- **設計・要件の正本**：要件は`00_master/Project-A_master.xlsx`、設計判断は`DECISIONS.md`、各工程の詳細は`01_requirements/`・`02_data-model/`・`03_ui/`の成果物を参照します。
- **実装**：Django設定は`05_app/backend/config/`、モデル・管理コマンド・サービス・テストは`05_app/backend/core/`にあります。
- **DB**：PostgreSQLのローカル構成は`05_app/database/compose.yaml`、Djangoマイグレーション履歴は`core/migrations/`にあります。
- **履歴と検証支援**：過去の会話記録は`99_chat-archive/`、トレーサビリティの生成・検証スクリプトはルートの`*.mjs`です。
- **実装計画**：作業単位の順序・完了条件・脱線防止ルールはルートの`IMPLEMENTATION_ROADMAP.md`を参照します。要件・設計詳細の正本は従来どおり各対応成果物です。

## 表示対象外

`.git/`、`05_app/backend/.venv/`、`node_modules/`、`.artifact-work/`、`__pycache__/`などのGit管理・依存パッケージ・作業生成物は、構成図を簡潔に保つため詳細表示していません。ローカル環境に存在する場合があります。

## 現行実装の範囲

第20作業単位20-1では、No.7原本のPDF・JPEG・PNG登録を専用サービス（`core/services/meal_menu_sources.py`）と非公開ストレージ（`core/meal_menu_source_storage.py`）で実装し、A-3の月間献立・日別メニュー、原本一覧・登録・詳細テンプレートを接続しています。No.7原本は`PROJECT_A_PRIVATE_MEAL_MENU_SOURCE_ROOT`で指定する非公開領域に保存し、Git対象外です。20-1は隔離テスト443件に成功し、2026-11-11に正式完了承認済み（DEC-140）です。

20-2では同じ非公開No.7保存先を使うCSV取込サービス（`core/services/meal_menu_csv_import.py`）と、取込条件・候補確認テンプレート（`meal_menu_csv_import.html`、`meal_menu_csv_review.html`）を追加し、A-3から読み込み・明示確定へ接続しています。候補は一時セッション状態で扱い、確定時のNo.7原本、No.8メニュー、No.29履歴を一体確定します。20-2はDEC-142により正式完了承認済みです（PostgreSQL隔離テスト458件成功・失敗0件・スキップ0件）。

現在はDjango・PostgreSQL開発基盤、No.1・2・3・4・5・6・7・8・16・17・19・20・21・23・24・25・29・30・31・32・37・38の物理モデル、初回セットアップ、職員向け共通権限判定・認証・セッション、認証情報の発行・失効、A-4職員管理、施設営業・水分換算・健康基準値設定、施設利用者一覧・登録・詳細、No.37初回曜日設定、No.4利用開始日登録、A-1本日の利用者一覧・水分記録・健康測定、食事メニュー・食事記録・気づき記録、第16作業単位16-1の活動マスタ、16-2の活動予定・A-3カレンダー、16-3の活動記録・A-1専用画面、16-4の活動観察記録、第17作業単位の写真・タグ・非公開画像取得（`core/models.py`、`core/services/activity_master.py`、`core/services/activity_plans.py`、`core/services/activity_records.py`、`core/services/photos.py`、`core/templates/core/activity_master_*.html`、`core/templates/core/activity_plan_calendar.html`、`core/templates/core/activity_record_list.html`、`core/templates/core/photo_list.html`）が`05_app/backend/`にあります。第14・15・16作業単位はユーザー正式完了承認済みです。16-1は新規13件を含む全280件、16-2は新規11件を含む全291件のPostgreSQL隔離テストに成功しました。16-3は2026-11-09に正式完了承認済みです。17は写真・タグ・非公開画像取得を実装し、新規14件を含む全338件のPostgreSQL隔離テストに成功、設計レビュー・ユーザー正式完了承認待ちです。15-3ではNo.23を追加し既存240件を含む267件のテストに成功し、15-3および第15作業単位全体は2026-11-08に正式完了承認済みです。No.26状態別削除影響確認は第22作業単位に引き継ぎます。No.37既存版の変更・訂正、No.31管理、No.39／40祝日取込、No.32の他設定、No.4の休止・再開・終了、その他の業務画面・業務機能は後続工程です。開発DBの適用状態や作業進捗の詳細は、最新の`README.md`を参照してください。


第22作業単位では22-1（DEC-155）・22-2（DEC-157）・22-3（DEC-160）の各区分が正式完了し、全体も2026-11-13に正式完了承認済み（DEC-161）です。22-3ではA2-2にNo.27公開切替・公開対象確認を追加し、`core/services/photos.py`・`core/services/notebooks.py`および`staff/notebook-photos/<relation_id>/image/`を利用します。公開処理は手動操作に接続し、定時実行には接続していません。DEC-159のC01補完により、公開時点の可変掲載情報をNo.29既存変更内容JSONへ版付きで保存し、公開後は保存値だけを表示します。欠損・破損時は元記録で代替せず表示を停止します。PostgreSQL隔離回帰555件成功、失敗0件、スキップ0件。旧公開データ件数は未確認で、開発DB `project_a_dev` に`core_notebook`テーブルがありません。

第23作業単位は23-1「AI連絡帳下書き生成」、23-2「時刻設定・定時生成・自動公開」、23-3「公開済み連絡帳・写真の共通例外訂正」、23-4「職員向け検索・過去履歴」に分割済み（DEC-162）。23-1は設計レビュー合格・正式完了承認済み（DEC-162）。23-2はA案（職員操作とシステム自動実行の入口を分離し、共通業務処理を再利用）をDEC-165で採用し、DEC-166でA-4画面配置を是正しました。連絡帳時刻設定は`/staff/settings/notebook-public/`のA-4「連絡帳・公開設定」に独立し、施設運営設定(`/staff/settings/facility-operation/`)とは別URL・別権限です。新規テンプレート`core/templates/core/notebook_public_settings.html`を追加し、職員ページから機能別閲覧権限でリンクします。第2セクションは「後続工程で対応予定」の案内のみです。専用T01〜T28・画面是正U01〜U12、PostgreSQL隔離全件回帰603件成功・失敗0件・スキップ0件を確認し、2026-11-13正式完了承認済み（DEC-167）です。管理コマンドを毎分起動する設定手順は`05_app/README.md`に記録し、Windowsタスク登録・有効化と実API通信は未実施です。23-3はDEC-168の実装とDEC-169の操作別権限是正を含め、2026-11-13に設計レビュー合格・正式完了承認済み（DEC-170）です。P01〜P14を確認し、専用テスト21件、PostgreSQL隔離全件回帰624件成功、失敗0件、スキップ0件。23-4は2026-11-14に設計レビュー合格・正式完了承認済み（DEC-172、専用10件・隔離全件回帰634件成功、V01〜V03合格、No.26・27・29前後比較一致）。24-1では固定「家族・本人」ロールとNo.3権限、No.4に紐づくアカウント管理、No.4連絡先メールへの認証情報発行・再発行・緊急失効、停止・再開を実装し、追加2テストを含む最終655件のPostgreSQL隔離テストに成功しました（失敗0件・スキップ0件、DEC-174）。24-1は2026-11-14に設計レビュー合格・ユーザー正式完了承認済みです。24-2はログイン・一時パスワード変更・最小ホーム・ログアウトを実装し、専用12テスト、PostgreSQL隔離全件回帰667件成功、失敗0件・スキップ0件です（DEC-175）。24-2は2026-11-14に設計レビュー合格・ユーザー正式完了承認済み。24-3はDEC-176により2026-11-14設計レビュー合格・ユーザー正式完了承認済み（専用33件・全件700件成功）。24-4および25は未着手です。第23作業単位全体は2026-11-14正式完了（DEC-173）、Chromeポップアップ設定の復元確認は未確認です。Project A全体は未完了です。

## AI連携接続口（第20作業単位20-3）

`core/services/meal_menu_ai_interface.py`は将来の原本入力・形式・対象年月と候補出力・要確認情報の型を定義し、読取呼出しは明示的に未実装例外で停止します。API通信・AI読取・新規URL・DB保存はありません。A-3「食事メニュー管理」には実行操作のない「今後対応予定」案内を表示します。

## 独立評価資材（保存済み・業務側とは別）

`05_app/backend/evaluations/meal_menu_ai/`には合成献立表12件、独立正解データ、オフライン既定のResponses API評価ランナー、模擬テストと手順書を保存しています。.results/はローカル専用・Git除外です。DEC-145後も保全しますが、業務アプリの接続口とは別の評価用資材であり、今回AI読取・精度評価は行いません。

`05_app/backend/core/test_meal_menu_integration.py`には20-4のT01〜T09統合確認のうち、既存テストで不足する4つの画面・権限横断ケースを記録します。通常の `manage.py test core` で自動検出されます。
