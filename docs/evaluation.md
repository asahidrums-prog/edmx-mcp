# 評価：EDMX を直接読む場合とツールを使う場合の比較

このツールを使うと得をするのはどんなときかを確かめるため、実際の SAP の EDMX 2 つで、AI が読む量（トークン数）を比べた記録です。

- 計測日：2026-12-08
- 使ったファイル：`CE_SALESORDER_0001`（OData V4、約 33 万文字）、`API_BUSINESS_PARTNER`（OData V2、約 55 万文字）、`API_SALES_ORDER_SRV`（OData V2、約 27 万文字。U2 の移行ケースだけで使用）
- 再現方法：`specs/` に上の 3 ファイルを置いて `uv run python bench/measure.py specs`（`API_SALES_ORDER_SRV` が無ければ U2 は飛ばす）

## 結論

- **EDMX を丸ごと読ませるのは論外**です。1 ファイルで約 9.5 万〜16 万トークンかかり、ツールの 100 倍以上になります。
- 本当の比較相手は「**grep で必要な所だけ読む**」やり方です。これと比べると、何か所も見る必要がある質問（URL 作成、登録データの作成、V2 から V4 への移行、項目名のチェック）ではツールが 2.5〜13 倍少なく済みます。正しさの面でも有利です。
- 逆に「1 か所を見るだけ」の質問（P3・P5・U3・U5）では、grep の方が少し少なく済みます。
- ツールを登録しておくだけで、説明文の分として**毎回約 1,900 トークン**かかります。1 回のやり取りで何度も EDMX を調べる作業でないと、元が取れません。

## 測り方

1. 各ケースで、正しい答えにたどり着くのに必要な手順を、grep とツールのそれぞれについて決めました。
2. grep 側は実際に `grep -oP` を実行し、「コマンド＋出力」の文字数を数えました。
3. ツール側は実際にツールを呼び、「呼び出し＋結果（AI に渡るのと同じ字下げなし JSON）」の文字数を数えました。
4. 3.5 文字を 1 トークンとして換算しました。

注意点

- **本物の AI に解かせた数字ではありません。**AI が回り道をすれば、どちらのやり方も増えます。
- grep 側は「AI が型名や正規表現を最初から正しく書ける」前提の**最良の場合**です。実際の EDMX は改行のない 1 行のファイルなので、普通の `grep` だと全文が返ってきてしまいます。
- 数字が小さくても、答えが正しく出せるとは限りません。正しさの観点は下の「ケースごとの詳細」に書いています。

## 想定した使う場面

| 場面 | 内容 | 対応するケース |
|---|---|---|
| OData の URL を書く | 絞り込み・並べ替え・展開を含む取得 URL | P1, P4 |
| 登録・更新の中身を作る | POST / PATCH で送ってよい項目、必須の項目 | U1, P2 |
| アクション・関数を呼ぶ | 呼び出しパスとパラメータ | P3, U3 |
| 既存コードの名前チェック | URL やコードの中の項目名が実在するか | U4, P5 |
| どの API を使うか探す | 複数の EDMX を横断して探す | U5 |
| V2 から V4 への移行 | 旧 API と新 API の名前の対応 | U2 |

## 結果

AI が読む量（トークンの概算）。かっこ内は手順の回数です。

| ID | ケース | grep | ツール |
|---|---|---|---|
| P1 | V4 受注＋明細の URL 作成 | 6,011（3） | 900（4） |
| P2 | V4 明細の登録・更新・削除の可否 | 2,717（1） | 419（1） |
| P3 | V4 アクションのパラメータ | 161（1） | 295（1） |
| P4 | V2 取引先＋住所の URL 作成 | 7,584（3） | 577（3） |
| P5 | V2 打ち間違いの修正 | 140（3） | 295（2） |
| U1 | 受注（ヘッダー＋明細）を登録する POST の中身 | 9,220（5） | 3,697（2） |
| U2 | V2 の受注取得 URL を V4 に書き換える（名前の対応表つき） | 5,981（4） | 1,737（6） |
| U3 | 明細の UpdatePrices を呼ぶ URL | 258（3） | 295（1） |
| U4 | 既存コードの項目名チェック（7 個中 1 個が誤り） | 731（7） | 111（1） |
| U5 | 与信（credit）の情報はどの API・どの項目か | 293（2） | 738（1） |
| 合計 | | 33,096 | 9,064 |

U5 のツール側は、`specs/` に 3 つ目のファイル（API_SALES_ORDER_SRV）を置いたことで検索対象が増え、2 ファイルのときの 699 から 738 になっています。

全文を読ませる場合は、V4 のケースで約 95,000、V2 のケースで約 157,000 です。

### 改善の経緯

計測で見つかった無駄を、その都度ツール側で直しました。

| 時点 | 変更 | 効果 |
|---|---|---|
| 初回 | — | P1〜P5 の合計 5,068 |
| 改善 1 | 結果を字下げなしの JSON 1 つで返す（以前は字下げ付き JSON と同じ内容の構造化データを二重に返していた）／`get_navigation` に `names` を追加 | P1〜P5 の合計 2,302（約 55% 減）。P4 は 2,829 → 577 |
| 改善 2 | 登録・更新に必要な情報を追加（下記）／アクションの呼び出しパスを追加 | U1 は 7,323 → 3,697。P1〜P5 は呼び出しパスの分だけ少し増えて 2,486 |

改善 2 で追加した機能

- `get_entity` の `writable="create"` / `"update"`：送ってよい項目だけを返す（自動で決まる項目、更新できない項目、キーを除く）
- `get_entity` の `include_flags=True` と `writable` で、V4 の次の情報も返す
  - `required_on_create`：登録時に必須の項目（`InsertRestrictions/RequiredProperties`）
  - `non_updatable`：更新できない項目（`UpdateRestrictions/NonUpdatableProperties`）
  - `navigation_insertable`：ナビゲーション経由でまとめて登録（deep insert）できるか（`NavigationRestrictions`）
- `get_operation` の `requests`：そのまま使える呼び出し方（HTTP メソッド、パス、Action なら本文）。Bound の操作は名前空間付きのパスで、紐づく型に EntitySet がないとき（ContainsTarget）は親の EntitySet から辿るパスを返す

## ケースごとの詳細

### P1　V4 受注＋明細の URL 作成

- 質問：受注先 17100001 の受注を新しい順に 10 件、明細の品目も一緒に取る URL を作って
- 期待する答え：`/SalesOrder?$select=SalesOrder,SoldToParty&$filter=SoldToParty eq '17100001'&$expand=_Item($select=SalesOrderItem,Product)&$orderby=SalesOrder desc&$top=10&$count=true`
- grep：EntitySet の一覧、`SalesOrder_Type` の定義全体、`SalesOrderItem_Type` の定義全体
- ツール：`search "sold-to"`、`search "product"`、`get_entity SalesOrderItem fields=[Product]`、`build_odata_query`
- 気をつける点：品目は `Material` ではなく `Product` という名前です。

### P2　V4 明細の登録・更新・削除の可否

- 期待する答え：登録はできない、更新と削除はできる
- grep：`Container/SalesOrderItem` 宛ての注釈のかたまり
- ツール：`get_entity SalesOrderItem include_flags=true`
- 気をつける点：grep の結果には、下の階層向けの「更新できない」という設定が入れ子で混じっています。読み間違えやすい箇所で、実際にツール自身も最初はここで間違えていました。

### P3　V4 アクションのパラメータ

- 期待する答え：ヘッダー用と明細用の 2 種類があり、どちらもパラメータは `PricingType`（1 文字の文字列）
- grep：`<Action Name="UpdatePrices"` の定義
- ツール：`get_operation UpdatePrices`

### P4　V2 取引先＋住所の URL 作成

- 期待する答え：`/A_BusinessPartner?$select=BusinessPartner,BusinessPartnerFullName,to_BusinessPartnerAddress/CityName&$expand=to_BusinessPartnerAddress&$top=10`
- grep：`A_BusinessPartnerType` の定義全体、遷移先を調べるための Association、`A_BusinessPartnerAddressType` の定義全体
- ツール：`get_navigation names=[to_BusinessPartnerAddress]`、`get_entity A_BusinessPartnerAddress fields=[CityName]`、`build_odata_query`
- 気をつける点：V2 は遷移先が Association という別の場所に書かれているので、grep では 2 段階で探す必要があります。

### P5　V2 打ち間違いの修正

- 質問：`CityNam` と `to_BusinessPartnerAddres` を使った URL を作って
- 期待する答え：`CityName` と `to_BusinessPartnerAddress` に直す
- grep：それぞれの名前を部分一致で探す
- ツール：1 回目の `build_odata_query` で候補が返り、直して 2 回目

### U1　受注（ヘッダー＋明細）を登録する POST の中身

- 期待する答え
  - 送ってよい項目：ヘッダー 54 個（90 個中）、明細 58 個（95 個中）。作成日・作成者などの自動で決まる項目は送らない
  - 必須の項目：`SalesOrderType`
  - 明細は単独では登録できない（`SalesOrderItem` は登録不可）が、受注から `_Item` 経由でまとめて登録できる
- grep：両方の型の定義全体、`Container/SalesOrder` の注釈、両方の型の自動計算項目（`Core.Computed`）の注釈
- ツール：`get_entity SalesOrder writable=create`、`get_entity SalesOrderItem writable=create`
- 気をつける点：必要な情報が EDMX の 4 か所以上に散らばっていて、grep では一番拾い漏れが起きやすいケースです。

### U2　V2 の受注取得 URL を V4 に書き換える

- 対象のコード（V2、API_SALES_ORDER_SRV）：
  `/A_SalesOrder?$select=SalesOrder,SoldToParty,SalesOrderDate,TotalNetAmount,TransactionCurrency,LastChangeDate,to_Item/SalesOrderItem,to_Item/Material,to_Item/RequestedQuantity,to_Item/RequestedQuantityUnit&$filter=SoldToParty eq '17100001'&$expand=to_Item&$top=10&$inlinecount=allpages`
- 期待する答え（V4、CE_SALESORDER_0001）：
  `/SalesOrder?$select=SalesOrder,SoldToParty,SalesOrderDate,TotalNetAmount,TransactionCurrency,LastChangeDateTime&$filter=SoldToParty eq '17100001'&$expand=_Item($select=SalesOrderItem,Product,RequestedQuantity,RequestedQuantitySAPUnit)&$top=10&$count=true`
- 名前の対応表

  | V2 | V4 | 手がかり |
  |---|---|---|
  | `A_SalesOrder` | `SalesOrder` | EntitySet 名 |
  | `to_Item` | `_Item` | ツールの候補 |
  | `LastChangeDate`（Edm.DateTime） | `LastChangeDateTime`（日時型） | ツールの候補。ラベルも「Changed On」と「Changed On/At」で近い。型が変わるので `$filter` の書き方も変わる |
  | `Material`（ラベル Material） | `Product`（ラベル Product） | 名前もラベルも違う。`search "product"` で見つける |
  | `RequestedQuantityUnit`（ラベル Requested Qty Unit） | `RequestedQuantitySAPUnit`（ラベル Requested Qty Unit） | ツールの候補は SAP 単位と ISO 単位の 2 つ。ラベルが同じ方を選ぶ |
  | `$select=to_Item/…` と `$expand=to_Item` | `$expand=_Item($select=…)` | V4 の書き方 |
  | `$inlinecount=allpages` | `$count=true` | V4 の書き方 |

- grep：V4 の受注と明細の型の定義全体、V2 の該当項目（ラベル付き）、V4 のラベルの注釈を 3 つのラベルで検索
- ツール：`build_odata_query`（`to_Item` のまま）→ `build_odata_query`（`_Item` に直して）→ V2 の `get_entity`（ラベル確認）→ `search "product"` → V4 の `get_entity`（候補の確認）→ 最後の `build_odata_query`
- 気をつける点
  - V2 と V4 で名前の違う項目はかなり多く、受注ヘッダーで 84 個中 22 個、明細で 96 個中 38 個ありました。ナビゲーションは `to_` が `_` に変わり、明細のものは `_Item…` という名前になります。
  - V4 の型の定義にはラベルが書かれておらず、別の場所の注釈にあります。grep でラベルを突き合わせるには、探す言葉を先に知っている必要があります（今回の grep の数字は、答えの `Product` を知っている前提です）。
  - `Material` → `Product` は、名前の候補でもラベルでも見つかりません。SAP の知識（S/4HANA では品目を Product と呼ぶ）が必要で、ツールでも AI が `search "product"` を思いつく必要があります。

### U3　明細の UpdatePrices を呼ぶ URL

- 期待する答え：`POST /SalesOrderItem(SalesOrder='…',SalesOrderItem='…')/com.sap.gateway.srvd_a2x.api_salesorder.v0001.UpdatePrices`、本文は `{"PricingType": "…"}`
- grep：アクションの定義、名前空間（Schema の行）、明細のキー
- ツール：`get_operation UpdatePrices`
- 気をつける点：grep の方が少し少ないですが、AI がキーの書き方や名前空間を正しく組み立てる必要があります。ツールは組み立て済みのパスを返します。

### U4　既存コードの項目名チェック

- 対象のコード：受注の `$select=SalesOrder,SoldToParty,SalesOrderDate,TotalNetAmount,TransactionCurrency` と、明細の `$select=Material,RequestedQuantity`
- 期待する答え：`Material` が存在しない（正しくは `Product`）
- grep：項目名ごとに 7 回探す
- ツール：`build_odata_query` を 1 回
- 気をつける点：grep では「どの型の項目か」まで確かめられません（`TransactionCurrency` は 6 つの型に出てきます）。ツールは正しい型に対して確かめます。ただし、候補は名前の似ている順なので `MaterialByCustomer` が出ます。正しい `Product` は `search "product"` で見つけます。

### U5　与信（credit）の情報はどの API・どの項目か

- 期待する答え：`API_BUSINESS_PARTNER` の `A_BPCreditWorthiness`（与信）や `A_CustomerSalesArea` の `CreditControlArea` など
- grep：両ファイルのラベルを「credit」で探す
- ツール：`search "credit"`（サービスを指定せず全部を横断）
- 気をつける点：grep は少なく済みますが、項目がどのエンティティに属するかは出てきません。ツールは所属のエンティティとサービスも返します。

## 分かっている限界

- **V2 から V4 への名前の対応づけ**は、AI がツールを何回か呼んで組み立てる形です。2 つのエンティティを比べて「片方にしかない名前」と「ラベルが同じ項目」を一度に返すツールがあれば、手順を減らせる見込みです（未実装）。
- **V2 には必須項目の情報がありません。**`required_on_create` などは V4 だけです。
- `build_odata_query` の候補は名前の似ている順なので、名前が大きく違うもの（`Material` と `Product`）は出てきません。
- `$filter` は項目名だけを確かめていて、値の型や書き方までは確かめていません。
