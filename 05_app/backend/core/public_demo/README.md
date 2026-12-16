# ひだより 固定デモ（DEC-234）

## STEP 6-3A｜公開安全条件（DEC-238、2026-12-16）

実メールと実AIは禁止。認証情報を配置せず、ダミーメール、空のAIキー、4役割・許可URL限定、入口以外の更新拒否、同一オリジンのCSPと疑似操作を維持。外部送信試行を検出したら即時閉鎖する。ネットワークの全面遮断は必須としない。実環境でSEC-01〜04を確認するまで[閉鎖・移行手順](DEPLOY.md)に従う。Windowsの内部レビューキー方式はクラウドの閉鎖手段には使えない。

## STEP 6-2｜Linux・PostgreSQL 18（DEC-237）

2026-12-15、入口・井上・森田・佐藤さんの家族・高橋さん本人・共通操作の6項目がユーザー合格。追加要望なし。DEC-236のローカルUXを正式完了した。PD-F01ではリンクのクエリを引き継いだPOSTが403になったため、フォームの送信先を / に固定。CSRFとクエリ付きPOST拒否を維持し、ブラウザー20通り・専用テスト4件合格。家族ホームの3px超過はデモ版のみ解消し、通常版は既存課題として維持する。

[管理画面の設定と移行手順](DEPLOY.md)。公開準備はcloud.py、cloud_gate.py、launch.pyを使う。以下は従来のWindows版の手順。実環境では従来の鍵・パスを使用しない。

## 体験入口（DEC-236、PD-01〜07）

下記の写真版起動例で runserver の直前に `$env:FIXED_ENTRY='tour'` を設定し、http://127.0.0.1:8013/ を開く。内部レビューと写真なし版に戻すときは `$env:FIXED_ENTRY='internal'` に戻して再起動する。未指定時も内部方式。単一プロセスのローカル専用で、署名Cookieとプロセス内の有効セッション照合を併用するため再起動後は再入場する。

井上・森田・佐藤さんの家族は12月25日、高橋さん本人は1月7日。PCは森田のみ全幅、他は390px。600px以下での入場は直接表示。体験日・操作体験・入口へ戻る操作は上部。実保存と外部送信は不可。通常版と共通の変更は家族向け表示文言のみ。

同じ設定で `python -m core.public_demo.check_tour`、起動中に `node core/public_demo/tour_check.cjs 8013` を実行する。内部方式では `python -m core.public_demo.check_review` を使用する。写真版5項目合格後の追加変更につき、ユーザー再レビュー待ち。

## 写真統合版（DEC-235）

同じローカル環境で次の review 設定を使用する。写真なし版への切戻しはサーバー停止後に FIXED_PHOTO_MODE を空にして再起動する。レビューキーは従来と共通。

~~~powershell
Set-Location 'C:\Project A\05_app\backend'
$env:DJANGO_SETTINGS_MODULE='core.public_demo.settings'
$env:FIXED_MODE='review'
$env:FIXED_PHOTO_MODE='1'
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8013 --noreload
~~~

写真版は photos-r1 配下で管理する。未使用の専用環境でのみ、変換済み incoming、candidates.json、defaults.json、親の写真なし run.json と専用鍵を用意する。写真モード1、FIXED_MODE を probe、build の順に設定し、各空DBで python -m core.public_demo.check_target を実行後、probe で plan_public_demo、build で apply_public_demo を実行する。試行用写真は probe-media に分離する。再投入禁止。review で python -m core.public_demo.check_photos と validate_public_demo を実行する。

固定保存はアプリ停止または読取専用下で pg_dump -Fc --no-owner --no-acl を使用し、media、台帳、設定・生成コード、検証結果を同梱する。SHA256SUMSの全件照合後、別の空DB project_a_demo_photos_restore_20261215_r1 に pg_restore --exit-on-error --single-transaction --no-owner --no-acl -U demo_photos_build -d project_a_demo_photos_restore_20261215_r1 database.dump を実行。空の restore-media へ media の内容をコピーし、demo_photos_view には読取権限のみ付与。FIXED_PHOTO_MODE=restore、FIXED_MODE=review で check_photos を実行し、8015で起動して node core/public_demo/photo_browser.cjs 8015 を実行。業務比較はローカルの写真なし閲覧DBを使用する。

原画像の色空間は不明。変換済みJPEGの画素をsRGBとして扱い、再圧縮せずICCを付与。位置は画像左から右の順。IMG01は未タグ、IMG08は人物と参加の一致を確認できず保留。以下の手順は写真なし版用。

ローカル限定。リポジトリの 05_app/backend でPowerShellを使用する。通常版の .env は使用しない。専用コンテナ project-a-fixed-r1（postgres:17、127.0.0.1:16432）と C:\Project A Data\public-demo\r1 が前提。認証鍵は同ディレクトリの *.key で、Git、配布資料、スナップショットに含めない。

## レビュー

Docker Desktopを起動し、専用コンテナが停止中なら docker start project-a-fixed-r1 を実行する。起動済みのサーバーと二重に起動しない。

~~~powershell
Set-Location 'C:\Project A\05_app\backend'
$env:DJANGO_SETTINGS_MODULE = 'core.public_demo.settings'
$env:FIXED_MODE = 'review'
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8013 --noreload
~~~

http://127.0.0.1:8013/ を開き、上記専用領域の review.key をローカルで参照して入力する。記録担当の井上、記録確認担当の森田、佐藤の家族、高橋本人に限定。シナリオの各アカウントには使用可能なパスワードを設定していない。レビューキーは公開認証に転用しない。画面の「終了」でセッションを破棄する。手動起動時は Ctrl+C で停止。専用DBも止める場合は docker stop project-a-fixed-r1 を使う。

体験日は初期2027-02-26、範囲2026-12-01〜2027-02-28。日付変更時は一覧に戻る場合がある。家族のホームは既存の全履歴と日付検索を併用する。操作体験は上部のサンプルと一部の既存フォームに限定。通常の業務更新・管理・アカウント操作・外部通信は許可しない。未検証の画面や公開認証は公開不可。

## 再生成と検証

現在のDBへの再投入不可。別の隔離環境で空の専用PostgreSQLと同じパスを用意する。専用インスタンスのみに demo_build（両DB所有者）、demo_view（公開用DBのCONNECT、publicのUSAGEとテーブルのSELECTのみ、既定トランザクション読取専用）を用意する。DBは project_a_demo_probe_r1 と project_a_public_demo_20261201_r1。外部接続・他DBアクセスは許可しない。新規のランダムな demo_build.key、demo_view.key、secret.key、review.key と空の media、保存済み defaults.json を専用領域に準備。defaults.json はUI確認環境の公開初期値・入浴枠・祝日を抽出したもので、生成時に水分量を150mLへ指定する。

専用設定を指定した新しいPowerShellで実行する。初回に限り probe と build の各モードで manage.py migrate --noinput --skip-checks を実行し、閲覧ロールに上記の読取権限を設定する。既存DBへの migrate は行わない。

~~~powershell
$env:FIXED_MODE = 'probe'
.\.venv\Scripts\python.exe manage.py plan_public_demo
if ($LASTEXITCODE -ne 0) { throw '試行失敗' }
$env:FIXED_MODE = 'build'
.\.venv\Scripts\python.exe manage.py apply_public_demo
if ($LASTEXITCODE -ne 0) { throw '投入失敗' }
$env:FIXED_MODE = 'review'
.\.venv\Scripts\python.exe manage.py validate_public_demo
.\.venv\Scripts\python.exe -m core.public_demo.check_review
node core/public_demo/browser_check.cjs
~~~

試行は検証DBで全件検証後にロールバックする。入力ハッシュごとの試行結果・日付と利用者の論理キー・run.json・全表と写真のハッシュを確認する。処理中断時は接続先と台帳を調べ、無条件に上書き・再投入しない。採番、実際の共通公開履歴の時刻、検証日時は実行ごとに異なる。No.29は共通公開処理の実行分だけを記録し、架空の職員操作は追加しない。

## 写真と固定保存

photos.py の candidates で来所・参加・イベント候補を抽出する。incoming に元JPEGを置き、人物位置・画像ハッシュ・利用者・日付・タグ・公開許可を目視確認してから prepare で関連案を作る。人物不一致なら保留。現段階で写真の書込みは行わない。写真統合版は別途、実体保存・No.24、25、27を公開処理より前に組み込み、公開済みの表示内容と家族の閲覧範囲を再検証する。

写真前の内部保管用に review モードで python -m core.public_demo.package を一度だけ実行する。snapshot-no-photos の SHA256SUMS を照合し、元のアプリ版・生成資産・defaults.json・run.json・mediaを揃える。DBダンプは非公開。復元は別の空インスタンスで、空DBの所有者を demo_build にし、pg_restore --exit-on-error --single-transaction --no-owner --no-acl -U demo_build -d project_a_public_demo_20261201_r1 database.dump を実行する。新規に鍵を発行し、閲覧権限を再設定して validate_public_demo と専用テスト、画面確認を行う。既存DBへの上書きは禁止。

## ファイルの役割

- management/commands/{plan,apply,validate}_public_demo.py と commands.py は試行・投入・検証の入口。
- scenario.json、plan.py、generate.py、validate.py、photos.py は承認データ、予定導出、生成、実績照合、写真受け入れを担当。
- settings.py、urls.py、review.py、review.js は専用接続・時刻の分離、アクセス制限と疑似操作を担当。
- check_review.py と browser_check.cjs は読取専用検証、package.py は内部保存を担当。通常版の実装ファイルは変更しない。
