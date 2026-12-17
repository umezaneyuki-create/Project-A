# ひだより公開デモ｜構成・運用・検証記録（DEC-240）

2026-12-17 20:00 JST、[ひだより](https://hidayori-demo.onrender.com/) をポートフォリオ用に正式公開した。ユーザー最終受入7/7、公開直前5/5、公開直後8/8合格。アプリは `a16f44e6f693068025e4985619d92bad7c62d946` のまま、追加改修・再デプロイなし。公開時はLive、Maintenance Mode：Disabled、Auto-Deploy：Off。

同日20:25:06 JST、[ポートフォリオTOP](https://yuki-umezane-works.onrender.com/) と[作品紹介](https://yuki-umezane-works.onrender.com/works/hidayori/index.html) に反映（`a7cff20a30439e0e99360e0edea947f14d422690`）。デモ導線4か所を含む技術検証22/22、ユーザー最終受入6/6合格。操作紹介動画は「公開準備中」。

公開前のDEC-239検証終了時はMaintenance Mode：Enabled。恒久公開はDEC-240で承認した。yuki-umezane-works のみ手動デプロイで掲載。既存環境への初期投入は繰り返さない。

公開優先ロードマップのSTEP 1〜7は実施完了。STEP 6・STEP 7の正式終了は、本更新の設計レビュー、ChatGPT情報源同期、GitHubへのコミット・Push完了後とする。DEC-239の安全条件と残存リスク5件、通常版の保留課題、実運用向けの残工程と完成条件を維持する。Project A全体の完成・実運用承認は含まない。

## 現行のB-2構成と運用

| 対象 | 確定構成 | 月額基本料金 |
|---|---|---|
| Render | Singapore、Starter 1台、hidayori-demo、Docker、Auto-Deploy Off、Maintenance Mode Disabled | 7ドル |
| Aiven | DigitalOcean Singapore、Developer-1、portfolio-demos / hidayori-demo-pg、PostgreSQL 18.7 | 5ドル |
| 写真専用永続ディスク | 1GB、`/var/data/hidayori` | 0.25ドル |
| 合計 | 承認時の月額基本料金 | 12.25ドル |

公開URLは https://hidayori-demo.onrender.com/ 。検証時のブランチは `redesign-202610`、稼働コミットは `a16f44e6f693068025e4985619d92bad7c62d946`。通常のDockerfile Pathは `05_app/backend/core/public_demo/Dockerfile`、ビルドコンテキストは `05_app/backend`。起動コマンドの上書き・Pre-Deploy Commandなし。

1. **復元・権限**　下記「固定版からの一回限りの移行」の手順を使用。空の専用DB `hidayori_r1` に非特権ロールで復元し、全36モデル、外部キー・インデックスを照合した。閲覧ロール `hd_reader` は読取り専用。書込み・権限昇格を拒否。SEC-04合格。SEC-02は `74.220.52.0/24` と `74.220.60.0/24` のみ許可。全IP許可なし、復元用PCの一時許可は削除済み。
2. **秘密情報・通信**　接続先は HD_HOST、HD_PG_HOST、HD_PG_PORT で指定。CA・閲覧パスワード・署名鍵は別々のSecret Files（ca.pem、reader、django）で管理し、実値は記録しない。管理・復元資格をアプリに渡さない。DBはCA付きTLS verify-full。外部HTTPSを強制し、正式Host、署名付きセッション、Secure・SameSite Strict、セッションのHttpOnly、CSRF、4役割と利用者別の閲覧制限を維持する。
3. **初期配置実績（INIT-01〜13）**　閉鎖中に同じサービスのDockerfile Pathを同階層の `Dockerfile.init` に一時変更。通常アプリを起動せず、公式ホスト鍵を照合したSSHで空のマウント先へ固定版の `media/photos/` を相対パスのまま転送した。マウント先・media・写真配下のディレクトリはroot:root 0555、写真はroot:root 0444、上位の /var/data はroot:root 0755。リンク・余剰なし、UID 10001で読取り可能、書込み・権限変更拒否、親の権限で削除・置換を防止。SEC-03合格。
4. **通常構成への復帰**　通常Dockerfileへ戻し、同じコミットを手動起動。初期配置用コンテナを終了し、UID 10001のGunicornを確認した。Renderの一時SSH公開鍵とローカル鍵ペアを削除済み。初期配置用root構成は復旧先に使わない。
5. **再起動時**　事前に閉鎖・Live・稼働SHA・通常設定・ディスク・基準値を確認。承認された再起動にはManual Deploy → Restart serviceを使用。復帰後、同じSHA、UID、PID 1、内部GET `/healthz` の200と外部3経路の503を確認する。内部は127.0.0.1:10000へ正式Hostと X-Forwarded-Proto: https を付け、転送を追わない。起動時とヘルスチェック時のガードがTLS使用・接続先・ロール・読取り専用・禁止権限を検査する。Web Shellで下記の照合を行い、親を含む所有者・権限も確認する。

```sh
python -B -c 'import django;django.setup();from core.public_demo.validate import fingerprint;print(fingerprint())'
ls -ld /var/data /var/data/hidayori /var/data/hidayori/media
find /var/data/hidayori/media/photos -printf '%u:%g %m %y\n' | sort | uniq -c
find /var/data/hidayori/media/photos -type f -printf '%s\n' | awk '{s+=$1}END{print NR,s}'
```

固定版SHA256SUMSの掲載対象は63/63件一致。写真は25枚、8,434,953 bytes、写真ディレクトリ6個。写真の集計は各相対パスとSHA-256を使用し、Linuxでは区切りを / にそろえる。

- DB全36モデル　`89fdb95d6fb6aa25eae0dc8b783ec24d45b484de008480ee874d474332846df7`
- Linux形式写真　`ee95202a95ec79d2ec9572fd03bd5a50f25952b9e282a7fa1703dfe0d626d825`

## STEP 6-5の検証結果（2026-12-17）

B1でSEC-01〜04を確定。B2は未認証の内部7/7件合格。/healthz と / は200、/experience/・/staff/today/・/family/ は302、/admin/・/media/photos/ は404。B3は設定3/3件合格。B4は xvptf から nljbr へ交代し、通常構成・保護状態と上記ハッシュを維持した。

SEC-01は承認済み代替検証で合格。DEC-238のローカル監視、クラウドのAIキー無効・ダミーメール・対象送信認証情報なし、起動ガード、専用Cron Job・Background Workerなし、B5の通信と固定データ一致を採用。実AI・実メールは禁止。クラウドのサーバー外向き通信は網羅的に監視しておらず、送信試行ゼロの実測とは扱わない。

### B5 公開経路のブラウザー検証（12/12項目合格）

| 項目 | 合格の根拠と範囲 |
|---|---|
| 1 開始前 | Live、同一SHA、外部3経路503、固定版63件一致を確認 |
| 2 体験開始 | フロアスタッフ・記録確認担当者・家族・本人の独立セッションで入場、退出、再入場に成功 |
| 3 職員権限 | 本検証で一般職員の水分登録、記録確認担当者のAI文例・公開の疑似操作に成功。一般職員は定義どおりAI文例あり・公開なし。追加検証で記録確認担当者の選択肢を取得できず、JavaScript生成完了前の取得が有力だが原因未確定 |
| 4 家族・本人 | 対象の公開連絡帳・写真は200、相互の他利用者データは404 |
| 5 未認証・権限外 | 未認証は入口へ転送、職員・家族間は403、管理・メディア直アクセスは404 |
| 6 非公開写真 | 家族・本人とも非公開の写真関連ID 19・9は404 |
| 7 Cookie・CSRF | 独立した4セッションでCookie属性を確認。CSRFなしの入口POSTは403 |
| 8 更新・アップロード | 空の更新・アップロード要求は各403。実データ入りの不正要求は試さず、既存のDB・写真保護証跡を併用 |
| 9 疑似操作・日付 | 水分、AI文例、公開、家族の連絡送信等の疑似操作と体験日変更が成功。固定データを維持 |
| 10 ブラウザー通信 | 本検証272件＋追加45件の計317件。外部宛て要求、予定外の更新要求、WebSocket接続の検出は各0件 |
| 11 閉鎖 | 18:24〜18:28 JSTの約4分間のみ一時公開（上限30分）。Maintenance Mode復帰後、外部 /・/healthz・/experience/ は全て503 |
| 12 終了後 | DB・写真ハッシュ、件数、容量、所有者、親を含む権限が基準と一致 |

非公開連絡帳は固定版に対象データがなくクラウド未検証。既存ローカル証跡を採用。全権限パターンは網羅せず、全件回帰テストは対象外。ポートフォリオ用デモに限定した判定で、介護施設の実運用に必要な安全性を全面的に保証しない。

証跡はGit管理外の `C:\Project A Data\public-demo\r1\photos-r1` に保管。固定版は `snapshot-photos/` の SHA256SUMS・run.json、ブラウザー記録は `evidence/` の B5-preflight-1797497865543.json、B5-live-1797499525643.json、B5-empty-1797499555789.json。Web Shell実測と判定はDEC-239に基づく上記記録を参照。

**公開・再公開**　異常時はMaintenance Modeを有効化する。情報漏えい・不正送信・侵入の疑いがあれば直ちにSuspendし、原因確認と安全性の再検証を行う。下記「異常時の停止・切戻し」を適用する。閉鎖中も内部接続を管理者に限定し、Maintenance Modeだけで送信停止と判断しない。復旧後は設定・権限・固定版一致を再確認し、設計レビューとユーザーの明示承認後に限り解除する。B5の承認は終了済みの一時公開に限る。

## 初回構築時の計画（2026-12-16、履歴）

以下の初回作業順序と契約前の条件は当時の記録。実施結果とSEC-01の代替検証範囲は上記DEC-239を適用する。既存の医院・ポートフォリオ用サービスや通常版の設定は使わない。

## 作業順序と公開判定（2026-12-16）

1. 設計承認後、対象ブランチとリモートを再照合し、一括反映した承認済みSHAを記録する。Renderの既存Hobby内に新規サービスだけを用意する。Auto-Deploy Offだけでは初回公開を防げない。初回に秘密ファイル・接続設定・写真を揃えず、launch.pyの起動拒否を維持する。初回デプロイ時点から[Maintenance Mode](https://render.com/docs/maintenance-mode)を有効にする。Blueprintなら maintenanceMode.enabled=true を初期構成に指定できる。Dashboardでは必須設定を渡す前にSettings → Maintenance ModeをONにし、外部から / と /experience/ が503で体験画面に到達しないことを確認する。閉鎖を確認できなければ中断。内部レビューキーはWindowsローカル専用。閉鎖中も内部ネットワーク・SSH経由は到達できるため管理者に限定する。
2. 新規Aivenのプロジェクト・サービス名と18系を確認し、接続元を復元端末とRenderの必要な範囲に限定。任意IP許可のまま投入しない。以下の固定版移行1〜6を実行。verify-full、復元専用ロール、hd_readerの権限と拒否結果を確認する。受渡しにはローカルの保護したPGPASSFILEと管理画面のSecret Filesを使い、チャット・Git・ログ・シェル履歴に実値を残さない。
3. Renderの閉鎖を継続。写真と権限が揃うまで実アプリは起動できない。ディスクは実行時のみ利用可能。初回の非公開ディスク準備に必要な稼働プロセスと、UID 10001とは別の配置主体を確保できるか先に確認する。[SSHとSCP](https://render.com/docs/disks)が利用可能な場合に限り手順7で25枚を配置し、親ディレクトリを含め読取専用にする。初回起動前に作業できない場合や別所有者を用意できない場合は停止し、初期配置方法の設計承認を得る。ガード解除や公開プロセスへの書込み許可は禁止。
4. Secret Filesと環境変数を設定し、Maintenance Modeのまま承認済みSHAを手動起動。外部503を再確認。内部経路で正しいHostとHTTPS終端条件を使い /healthz の200、固定版移行8、4役割・日付・PD-F01、CSRF・Cookie・権限、DBと写真の更新拒否、再起動後の保持を確認。外部の偽装転送ヘッダーを受け付けないこと。閉鎖状態で実ブラウザー検証経路を確保できなければ解除せず設計に戻す。
5. SEC-01の送信監視を実環境でも実施。メール・AIの秘密がないこと、通常機能の直接実行拒否、疑似入力・文例・公開・送信、サーバー送信試行とブラウザー宛先を確認。実サービスへの試験送信は禁止。SEC-02〜04も従来の条件どおり確認し、証跡と停止手順をレビューする。未確認・不合格が残れば閉鎖継続。
6. 一般公開の明示承認後にだけMaintenance ModeをOFF。キー不要の4入口、HTTPS、画像制限と通信を再確認する。Auto-DeployはOffのまま。

## 異常時の停止・切戻し

- 外部送信の疑い、権限逸脱、書込み、秘密漏えい、データ不一致などがあれば直ちに対象Web ServiceのMaintenance ModeをON。外部から入口と保護URLの503を確認する。これは受信停止であり、送信や既存処理は止まらない。送信疑い・侵害時は直ちに当該サービスをSuspendし、停止確認、対象DB接続の遮断・失効、必要な秘密の交換を行う。閉鎖できない場合もSuspendを優先する。
- 時刻、SHA、対象経路、拒否結果を秘密・本文抜きで保全。既存サービスや固定版を変更しない。閉鎖下で直前の安全確認済みSHAと設定に手動で戻す。ディスク・DBはコードの切戻し対象外。安全版がない初回、または整合性不明なら停止を継続。再検証と再承認後だけ解除する。

## SEC-01 ローカル検証履歴

DEC-237のネットワーク隔離実測は下記に保存。DEC-238では同じイメージの一時コンテナに通常経路と隔離DB経路を付与。既定経路とループバック模擬受信、監視の陽性対照を確認後、Python監査フックでDB名解決を除く外部接続・HTTP・SMTP等の試行を送信前に捕捉し、メールバックエンドと連絡帳AIの呼出しも監視。4役割で対象外GET 12件・POST 28件を拒否し、送信試行0件。Chromeでは4役割の表示、写真、疑似入力・AI文例・公開・連絡を確認。142要求中、外部宛てと入口以外の更新要求はいずれも0件。検証用監視は本番には導入していない。ネイティブ通信の全量監査・全面遮断の保証は含まない。

## 契約前に判断すること

- [Render送信元IP](https://render.com/docs/outbound-ip-addresses) はリージョン内で共有される。Dashboard の Connect → Outbound に表示される全CIDRを確認する。[Aiven側](https://aiven.io/docs/platform/howto/restrict-access)で限定できること、Developer-1で不要な全許可を除けることを確認する。作業端末の固定IPは復元中だけ許可する。
- SEC-01 B案ではアプリ側の多層的な外部送信防止と実環境監視を必須とする。ネットワーク全面遮断は追加防御。Aivenの接続元制限は独立した必須確認事項。
- [Render永続ディスク](https://render.com/docs/disks)は実行時のみ利用可能。初回起動前に非公開で写真を投入し、ディスク上で所有者分離できる方法を確認する。準備前はアプリが起動を拒否する。公開用プロセスに書込み権限を付けて回避しない。
- 確認前の自動初回デプロイや公開到達を避ける。非公開での初期化・検証手段、料金・リージョン・容量の確定が先。月額想定はDB $5、Web $7、ディスク $0.25。請求保証なし。

## 管理画面

|対象|指定内容|
|---|---|
|Aiven|portfolio-demos → PostgreSQL → Developer / Asia Pacific / Developer-1 / hidayori-demo-pg。18、1 CPU、1 GB、8 GBを確認。詳細リージョン・バージョンの個別指定は前提にしない|
|Render|既存Hobby → New Web Service → GitHub umezaneyuki-create/Project-A、redesign-202610 の承認済みコミットを照合。Singapore、Docker、Starter、1台|
|ビルド|Root Directory は空欄、Docker Context は `05_app/backend`、Dockerfile Path は `05_app/backend/core/public_demo/Dockerfile`（いずれもリポジトリ起点）。CMDを使用、Pre-Deployなし。Auto-Deploy は [Off](https://render.com/docs/deploys)、Manual Deployで承認済みSHAを指定|
|実行|1 GB disk → `/var/data/hidayori`。Health Check Path は `/healthz`。HTTPSのRender提供URL。PORTはRender提供値（検証10000）|
|環境変数|HD_HOST は完全な単一ホスト名のみ（*.onrender.comの実名）、HD_PG_HOST はAiven提示のサービスFQDN、HD_PG_PORT は直結ポート。DB名 hidayori_r1、ロール hd_reader 固定。ホストの形式が検査条件と異なれば停止する|
|[Secret Files](https://render.com/docs/docker-secrets)|django（独立した50文字以上の乱数）、reader（閲覧用パスワード）、ca.pem（AivenプロジェクトCA）。/etc/secrets 配下。ビルド時に読み込まない。構築用鍵・DB URL・メール・AIキー・HD_LOCAL_TLS・FIXED_*は設定しない|

Gunicorn 1 worker / 2 threads。セッション失効管理はプロセス内のため増設・複数worker化しない。再起動後は再入場する。HTTPS終端が外部の転送ヘッダーを上書きすること、直アクセス遮断、Secure Cookie・CSRF・Host拒否を実環境で確認する。DBは[verify-fullとCA](https://aiven.io/docs/products/postgresql/howto/list-code-samples)でホスト名まで照合。[Developerの既定接続数](https://aiven.io/docs/products/postgresql/reference/pg-connection-limits)は15で予約枠あり。通常2接続想定、閲覧ロール上限4、接続5秒・SQL8秒・再利用30秒。実値は SHOW max_connections で再確認。

## 固定版からの一回限りの移行

1. 移行元は `C:\Project A Data\public-demo\r1\photos-r1\snapshot-photos` のみ。SHA256SUMS自身を除く全63件をSHA-256と相対パスで照合し、余分・不足・不一致で停止。database.dump と media のみを移送する。run.json は隔離検査の参照専用。保存版のコードを稼働用に戻さない。
2. 18系の pg_restore -l でPG17.11のCUSTOM形式、元DB project_a_public_demo_photos_20261215_r1、拡張・所有者・ACLを確認。ローカル版に追加拡張やACL項目なし。[Aiven移行資料](https://aiven.io/docs/products/postgresql/howto/migrate-pg-dump-restore)と[権限制限](https://aiven.io/docs/products/postgresql/concepts/dba-tasks-pg)を確認する。
3. 新規サービスのみで管理者が非特権の hd_restore と hd_reader を作成。両者に管理権限・相互所属を付与しない。新規DB hidayori_r1 の所有者は hd_restore。既存同名なら停止。閲覧ロールは LOGIN CONNECTION LIMIT 4、default_transaction_read_only=on。DBのPUBLICの全権限を取り消し、hd_readerにCONNECTのみ付与。publicスキーマのPUBLICのCREATEを取り消す。管理者はアプリに渡さない。
4. 隔離移行端末で PGHOST・PGPORT・PGDATABASE・PGUSER・PGSSLROOTCERT・PGSSLMODE=verify-full を固定。パスワードは保護されたPGPASSFILE。管理画面のプロジェクト、サービス、FQDN、ポートを独立照合し、current_database()、current_user、session_user、server_version_num、pg_stat_ssl とpublicスキーマの空状態を確認。移行先が上記新規DB、hd_restore、18系、TLSかつ空でなければ中止。開発・既存DBへ向けない。
5. 固定版ディレクトリで `pg_restore --dbname=hidayori_r1 --no-owner --no-acl --single-transaction --exit-on-error database.dump`。--clean・--create・特権によるトリガー停止は禁止。エラーを無視しない。再投入せず原因を確認する。
6. [閲覧権限](https://aiven.io/docs/products/postgresql/howto/readonly-user)はpublicのUSAGEと、復元したcore_接頭辞の36表とdjango_migrationsのSELECTのみ。django_session、シーケンス、将来の表への包括付与は不要。hd_readerで全表の更新権限なし・CREATE/TEMPなし・復元ロールへの切替拒否を確認。復元権限は移行完了後にログイン停止または隔離する。
7. 初期配置専用の非公開手段で空のディスクに media/photos 以下の相対パスを保持して25枚だけ配置。シンボリックリンク禁止。親も含め実行UID 10001とは別所有者としディレクトリ0555・ファイル0444相当。秘密やdumpは配置しない。25件のサイズと各SHAを照合。静的配信は/assetsだけ。写真は認証付きビューのみ。
8. 検証端末から全モデルの主キー順の全列と画像ハッシュを照合。固定版run.jsonのfingerprint 2値と一致必須。写真は比較時のみWindows区切りに正規化。再起動後の確認、全4役割、日付、未認証・他利用者拒否、実送信遮断を実サービスでも再確認する。不一致なら公開せず停止し、既存資産を上書きしない。

## ローカル検証の再確認

専用ネットワーク hd237-net（internal）、DB hd237-db、専用ボリューム hd237-data / hd237-media / hd237-local / hd237-tls。hd237-loop がローカル限定で18432をDB、8443をTLS終端してアプリ10000へ転送。TLS証明書はローカル専用・14日。アプリはHD_LOCAL_TLS=1、HD_HOST=127.0.0.1、HD_PG_HOST=hd237-db、HD_PG_PORT=5432。ローカル証明書・署名鍵・閲覧資格は /local のみにマウント。公開環境ではこの設定を流用しない。

- backendをカレントに `docker build -f core/public_demo/Dockerfile -t hd237-web:local .`。実行は非root、読取専用、/tmpはtmpfs、512MiB、0.5CPU。写真用ボリュームを /var/data/hidayori にroマウント。既存8013とは独立。
- 起動後 `docker exec hd237-app python -m django check` と `docker exec hd237-app python -m django makemigrations --check --dry-run`。check_cloud.py はテスト専用コンテナで同じ制限・環境変数を使用し /app/check_cloud.py、固定版run.jsonを /reference.json にそれぞれroでマウントして python check_cloud.py を実行。公開稼働イメージには含めない。
- Chrome検証は検証用web.crt公開鍵のSHA-256（DER SPKIをBase64化）をHD_LOCAL_PINに設定し `node core/public_demo/tour_check.cjs linux`。検証用TLS例外は当該公開鍵のみに限定。PG側の検証は無効化しない。

## 2026-12-15 ローカル実測

- 17.11から18.7へ復元。36モデルの全列・関連・公開状態が一致。90日、営業70日、利用者12、職員6、家族・本人10、延べ396人日、公開連絡帳396、メッセージ198、写真25、タグ33、関連33、公開関連27。画像閲覧12許可・54拒否。再起動後も一致。
- Python 3.14.11、Django 5.2.19、psycopg/binary 3.3.8、Pillow 13.0.0、Gunicorn 23.0.0、WhiteNoise 6.9.0。DB TLS 1.3。更新・DDLは25006、復元ロール切替は42501。読取ロールは表更新権限なし。アプリの外部宛てデフォルト経路なし。ローカルの結果はクラウド側の保証には使わない。
- DB 14,268,095 bytes、写真 8,434,953 bytes。0.5 CPU・512 MiB制限時のアプリ測定値92.51 MiB、ブラウザー検証時ピーク136.59 MiB、再起動後の検査プロセス込みピーク138.62 MiB、OOM 0。DBコンテナのピーク130.70 MiB。少数の逐次操作での確認で、同時負荷試験は含まない。
- 初期のGunicorn直接TLSでは接続待ちが発生。最終構成は専用転送側でHTTPS終端しX-Forwarded-Protoを上書き、内部HTTPでGunicornへ接続。Chromeで1366/820/390px、4役割のパラメーター付き入場・疑似操作・日付と表示切替に合格。Django checkとmakemigrations --check --dry-runも合格。

再開時は Docker Desktop で hd237-db を起動し、pg_isready 成功後に hd237-app、hd237-loop の順で起動する。期限切れのローカル証明書は検証専用に再発行し、検証を無効化しない。既存8013のレビューにはこれらのコンテナは不要。
