# CHANGELOG.md

Project A の変更履歴を記録する。

---

## 2026-09-21

### 属性設計確定・情報源同期運用の整備

- 属性設計をユーザー承認済み・ローカル正本確定として整理
- `02_data-model/03_attributes.md` の状態表記を、ユーザー承認済み・ローカル正本確定・独立照合済みに更新
- `README.md` に、`C:\Project A\` 配下の承認済みファイルを現行正本とする運用を反映
- `00_master/Project-A/PROJECT_INSTRUCTIONS.md` に、ChatGPT情報源を参照スナップショットとし、差分ファイルのみ更新する運用を反映
- `DECISIONS.md` にDEC-034として正本・情報源スナップショットの分離方針を記録
- ChatGPTプロジェクト側の情報源を直接変更する操作は行っていない
- 今回の運用整理に伴うBR・FR・NFR・DR、Entity、ER、UIの変更はない

### 属性設計：要介護度の必須条件整合修正

- `02_data-model/03_attributes.md` のNo.4「施設利用者」における要介護度の設計上の注意を修正
- 要介護度を登録時の必須入力とし、未設定状態を許容しない確定方針に統一
- 値候補（要支援1・2、要介護1～5）は変更していない
- `DECISIONS.md` にDEC-033として今回の主要設計判断を記録
- `02_data-model/data-dictionary.xlsx` の要介護度に対応する属性情報も同期
- Entity・ER・BR・FR・NFR・DRおよびREADME.mdは変更していない

### 属性設計：日別送迎利用者変更の整合修正

- `02_data-model/03_attributes.md` のNo.15「日別送迎利用者変更」における、送迎便IDと日別送迎便変更IDの排他条件を修正
- 両属性は必ずどちらか一方のみ設定し、両方設定および両方未設定を禁止する確定方針に表現を統一
- `02_data-model/data-dictionary.xlsx` の対応する属性・設計ルールも同一趣旨に同期
- `02_data-model/02_ER.md` の排他ルールおよび `DECISIONS.md` のDEC-008と整合することを確認
- README.mdの進捗・次工程に変更は不要のため更新していない

### 属性設計：システム設定の整合修正

- `02_data-model/03_attributes.md` のNo.32「システム設定」における「設定変更履歴」を修正
- 使用済みの入浴時間枠設定は、旧設定を無効状態で保持し、新設定を別レコードとして追加する確定方針に表現を統一
- `02_data-model/data-dictionary.xlsx` の対応する設計ルールも同一趣旨に同期
- `DECISIONS.md` のDEC-006および `02_data-model/02_ER.md` と整合することを確認
- README.mdの進捗・次工程に変更は不要のため更新していない

### 属性設計のローカル移行・独立照合

- `02_data-model/03_attributes.md` を作成
- `02_data-model/data-dictionary.xlsx` を作成
- マスターExcelの属性設計から、32エンティティ・326属性・131設計ルールを移行
- Entityとのエンティティ網羅性、PK/FK、属性重複、確定状態を照合
- MarkdownとExcelの属性内容を照合
- ER設計の再検討・変更は実施していない
- README.mdの進捗と次工程を更新

### 照合結果

- エンティティ不一致：なし
- 属性重複：なし
- PK未設定・重複：なし
- 未解決FK参照：なし
- 未確定属性：なし
- Excel数式エラー：なし

## 2026-09-20

### ローカルプロジェクト移行

- Project A のローカル管理環境を作成
- README.md を作成
- PROJECT_INSTRUCTIONS.md を作成
- DECISIONS.md を作成
- _master.xlsx を作成
- Chat / Work 共通の作業ルールを定義

### 目的

クラウド上の過去チャットへの依存を減らし、
Project A の確定情報をローカルファイル中心で管理できる状態へ移行する。
