# EDMX Spec MCP Server — 仕様書

SAP Business Accelerator Hub からダウンロードした OData の EDMX（サービスメタデータ）を解析し、
AI コーディングエージェントが **必要な部分だけ** を取得できるようにする MCP サーバー。

Python 学習コースの自由成果物として作成する。実装は Claude Code で進める。

> **改訂メモ（2026-11-17）**：仕様レビューで 14 件の論点を決定し反映した。変更箇所には【変更】を付けている。
> 決定の一覧は `decisions.md` を参照。

---

## 1. 目的と背景

- S/4HANA などの標準 API の EDMX は 1 ファイルが数 MB になることもあり、そのまま AI に読ませるとコンテキストを圧迫する
- AI は SAP のエンティティ名・フィールド名をもっともらしく捏造しやすい
- MCP サーバーが EDMX を事前に解析し、「このエンティティのキーとフィールドだけ」「このキーワードに関係する項目だけ」を返すことで、
  AI が正確な名前でコード（OData 呼び出し、CAP の外部サービス定義、Fiori 等）を書けるようにする

## 2. スコープ

### やること
- ローカルフォルダに置いた EDMX ファイルの読み込み・解析（OData V2 / V4 両対応）
  - 【変更】**主な対象は V4**。V4 を先に実装し、V2 は後から対応する
- エンティティ、プロパティ、キー、ナビゲーション、Function Import / Action の照会
- 【変更】ComplexType・EnumType の照会
- キーワード検索（名前とラベル）
- フィールド名を検証したうえでの OData クエリ URL の組み立て

### やらないこと
- api.sap.com への自動ログイン・スクレイピング（仕様ファイルは手動でダウンロードする）
- 実 SAP システムやサンドボックスへの接続（発展課題として後述）
- EDMX の書き換え
- 【変更】`$filter` 式の完全な構文解析（項目名の簡易検証のみ行う。§9 参照）

## 3. 技術スタック

| 項目 | 採用 |
|---|---|
| 言語 | Python 3.11 以上 |
| MCP | 公式 Python SDK（`mcp[cli]` 2.x）の `MCPServer`（1.x の `FastMCP` から改名）【変更】 |
| XML 解析 | 標準ライブラリ `xml.etree.ElementTree` |
| パッケージ管理 | `uv` |
| テスト | `pytest` |
| トランスポート | stdio（Claude Code からローカル起動） |

> MCP Python SDK は更新が速いので、実装前に公式 README で import パスと起動方法を確認すること。
> 【変更】実装時点（2026-12）の SDK は 2.x で、`FastMCP` は `MCPServer` に改名されている（`from mcp.server.mcpserver import MCPServer`）。使い方（`@mcp.tool()`、`mcp.run()`、`mcp dev`）は同じ。

## 4. ディレクトリ構成

```
edmx-mcp/
├── pyproject.toml
├── README.md
├── SPEC.md                 # この仕様書
├── .gitignore              # specs/ を除外する
├── specs/                  # ダウンロードした EDMX を置く（Git 管理外）
│   └── API_BUSINESS_PARTNER.edmx
├── src/edmx_mcp/
│   ├── __init__.py
│   ├── server.py           # MCPServer の定義とツール
│   ├── models.py           # dataclass による内部モデル
│   ├── parser.py           # EDMX → 内部モデル（V2/V4）
│   ├── repository.py       # フォルダ読み込み・キャッシュ・名前解決
│   └── query.py            # 検索・URL 組み立て
└── tests/
    ├── fixtures/           # 手作りの小さな EDMX（V4 用・V2 用）
    ├── test_parser.py
    ├── test_repository.py
    ├── test_query.py       # 【変更】検索と URL 組み立ての単体テスト
    └── test_tools.py
```

- SAP からダウンロードした EDMX は再配布しない。`specs/` は `.gitignore` に入れ、README に「各自ダウンロードして配置」と書く
- テストには SAP のファイルではなく、自分で作った小さな EDMX を使う

## 5. 設定

| 環境変数 | 内容 | 既定値 |
|---|---|---|
| `EDMX_DIR` | EDMX を置いたフォルダ | `./specs` |

- 対象拡張子は `.edmx` と `.xml`
- **サービス名はファイル名（拡張子なし）** とする。例：`API_BUSINESS_PARTNER.edmx` → `API_BUSINESS_PARTNER`
- 【変更】同じサービス名で `.edmx` と `.xml` が両方ある場合は **`.edmx` を優先** し、`.xml` は無視する。警告ログを出し、`list_services` の該当サービスに `warning` を付ける

## 6. 内部モデル（models.py）

```python
@dataclass
class Property:
    name: str
    type: str                 # 例: "Edm.String"、"AddressType"（名前空間なし）
    nullable: bool = True
    max_length: int | None = None
    label: str | None = None  # V2: sap:label / V4: Common.Label
    flags: dict[str, bool] = field(default_factory=dict)  # creatable, updatable, filterable など
    type_kind: str = "primitive"  # 【変更】"primitive" | "complex" | "enum" | "entity"
    is_collection: bool = False   # 【変更】Collection(...) だったか

@dataclass
class NavigationProperty:
    name: str
    target_type: str          # 遷移先 EntityType 名（名前空間なし）
    multiplicity: str         # "1" | "0..1" | "*"

@dataclass
class EntityType:
    name: str
    keys: list[str]
    properties: list[Property]
    navigation: list[NavigationProperty]
    label: str | None = None

@dataclass
class ComplexType:            # 【変更】追加。キーを持たない項目のまとまり
    name: str
    properties: list[Property]
    navigation: list[NavigationProperty]
    label: str | None = None

@dataclass
class EnumMember:             # 【変更】追加
    name: str
    value: str | None
    label: str | None = None

@dataclass
class EnumType:               # 【変更】追加（V4 のみ）
    name: str
    underlying_type: str      # 既定 "Edm.Int32"
    is_flags: bool
    members: list[EnumMember]

@dataclass
class EntitySet:
    name: str
    entity_type: str
    label: str | None = None                              # 【変更】追加
    flags: dict[str, bool] = field(default_factory=dict)  # 【変更】追加: creatable, updatable, deletable など

@dataclass
class Operation:              # V2: FunctionImport / V4: Action・Function
    name: str
    kind: str                 # "function_import" | "action" | "function"
    http_method: str | None
    parameters: list[Property]
    return_type: str | None
    is_bound: bool = False            # 【変更】追加
    binding_type: str | None = None   # 【変更】追加: Bound の場合の紐づき先の型名（名前空間なし）

@dataclass
class Service:
    name: str
    file: str
    odata_version: str        # "2.0" | "4.0"
    namespaces: list[str]     # 【変更】namespace: str から変更。ファイル内の全 Schema の名前空間
    entity_types: dict[str, EntityType]
    complex_types: dict[str, ComplexType]   # 【変更】追加
    enum_types: dict[str, EnumType]         # 【変更】追加
    entity_sets: dict[str, EntitySet]
    operations: dict[str, list[Operation]]  # 【変更】同名のオーバーロードを全部保持するためリストに
```

## 7. EDMX 解析のポイント（parser.py）

### 共通
- 名前空間が V2/V4 で異なるため、`ElementTree` の **`{*}` ワイルドカード**（例：`root.iter("{*}EntityType")`）で名前空間を無視して探す
- `Type="API_BUSINESS_PARTNER.A_BusinessPartnerType"` のような修飾名は、最後の `.` 以降を型名として扱う
- `Collection(...)` は外して中身を取り出す
- 【変更】**1 ファイルに複数の Schema がある場合は全 Schema をまとめて読む**。型は名前空間なしの名前で管理し、別の Schema で同じ名前が出たら警告ログを出す（後勝ちにせず先勝ち）
- 【変更】プロパティの型が ComplexType / EnumType のときは `type_kind` に記録する

### OData V4（`edmx:Edmx Version="4.0"`）【変更】V2 より先に実装する
- `NavigationProperty` は `Type` を直接持つ。`Collection(...)` なら `*`、`Nullable="false"` なら `1`、それ以外は `0..1`
- 【変更】ラベル（`Common.Label`）は次の **両方** から読む
  1. 外部の `Annotations Target="Namespace.Type/Property"` 配下の `Annotation`
  2. `Property` / `EntityType` などの子要素として直接書かれた `Annotation`（インライン）
  - 両方にある場合はインラインを優先する
- 【変更】`Term` のエイリアスは `edmx:Reference/edmx:Include` の `Namespace` と `Alias` から辞書を作って解決する。`Common.Label` でも `SAP__common.Label` でも、正式名 `com.sap.vocabularies.Common.v1.Label` として判定する。`Annotations` の `Target` に含まれる名前空間エイリアス（`Schema` の `Alias` 属性）も同様に解決する
- 【変更】EntitySet の flags は `Capabilities` 語彙から変換する
  - `Capabilities.InsertRestrictions/Insertable` → `creatable`
  - `Capabilities.UpdateRestrictions/Updatable` → `updatable`
  - `Capabilities.DeleteRestrictions/Deletable` → `deletable`
  - 注釈がなければ `True`（OData の既定）
- `Action` / `Function` と `EntityContainer` 内の `ActionImport` / `FunctionImport`
  - 【変更】同じ名前の Function / Action は上書きせず、すべてリストに保持する（オーバーロード）
  - 【変更】`IsBound="true"` の場合は `is_bound=True` とし、最初の `Parameter`（binding parameter）の型を `binding_type` に入れる。binding parameter は `parameters` には含めない
- 【変更】`ComplexType` と `EnumType`（`Member` の `Name` / `Value`、`IsFlags`、`UnderlyingType`）を読む

### OData V2（`edmx:Edmx Version="1.0"`）
- `Schema/EntityType` → `Key/PropertyRef`、`Property`、`NavigationProperty`
- ラベルや操作可否は SAP 独自属性 `sap:label`, `sap:creatable`, `sap:updatable`, `sap:filterable` など
  - 属性キーは `{http://www.sap.com/Protocols/SAPData}label` の形になる
  - 【変更】`sap:creatable` / `sap:updatable` / `sap:deletable` は **EntitySet** の属性として読み、`EntitySet.flags` に入れる。属性がなければ `True`
- `NavigationProperty` は `Relationship` + `ToRole` しか持たないので、
  `Association` の `End`（`Role` が `ToRole` と一致するもの）から **遷移先の型と Multiplicity** を解決する
- `EntityContainer/EntitySet`、`EntityContainer/FunctionImport`（`m:HttpMethod` 属性）
- 【変更】`ComplexType` も読む（V2 に EnumType はない）

### 性能とキャッシュ
- 起動時またはサービス初回アクセス時に 1 回だけ解析し、メモリにキャッシュする
- 【変更】ツール呼び出しのたびにファイルの更新日時（mtime）を確認し、変わっていれば再解析する。新しく置かれたファイル・削除されたファイルも次の呼び出しで反映する
- 【変更】解析に失敗したファイルがあっても他のサービスは使えるようにする。失敗したファイルは `list_services` に `error` 付きで表示し、そのサービスへの照会はエラー（理由付き）を返す

## 8. 名前解決（repository.py）

利用者（AI）は EntitySet 名と EntityType 名を混同しやすいので、どちらでも受け付ける。

- 例：`A_BusinessPartner`（EntitySet）でも `A_BusinessPartnerType`（EntityType）でも同じエンティティを返す
- 【変更】ComplexType 名・EnumType 名も受け付ける（§9 `get_entity`）
- 大文字小文字は区別しない
- 見つからない場合はエラーにせず、`difflib.get_close_matches` で **候補を返す**（AI が自己修正できるように）
- 【変更】1 つの EntityType を複数の EntitySet が使っている場合は、該当する EntitySet をすべて返す（`entity_sets` リスト）。EntitySet 名で指定された場合はその EntitySet をリストの先頭に置く
- 【変更】解決の優先順：EntitySet 名 → EntityType 名 → ComplexType 名 → EnumType 名

## 9. MCP ツール仕様（server.py）

すべて読み取り専用。出力は **コンパクトな JSON（dict）** を基本とし、巨大な出力を避ける。
各ツールの docstring は AI がツールを選ぶ手がかりになるので、用途と使いどころを具体的に書く。

| ツール | 引数 | 返すもの |
|---|---|---|
| `list_services` | なし | サービス名、OData バージョン、EntitySet 数、ファイル名。【変更】解析失敗時は `error`、重複ファイルがあれば `warning` |
| `get_service_overview` | `service`, 【変更】`offset=0`, `limit=100` | EntitySet 名と対応する EntityType 名・ラベル・【変更】flags（creatable 等）の一覧、Operation 名の一覧（プロパティは含めない） |
| `search` | `keyword`, `service=None`, `limit=20` | 名前・ラベルに一致したエンティティ／プロパティ／操作。種別・所属・ラベル付き。【変更】一致度順に並べ、`total` も返す |
| `get_entity` | `service`, `entity`, `fields=None`, `include_flags=False`, 【変更】`offset=0`, `limit=100` | キー、プロパティ（`fields` 指定時はその項目のみ）、ナビゲーション。【変更】ComplexType / EnumType も指定可能 |
| `get_navigation` | `service`, `entity` | ナビゲーション名、遷移先エンティティ、多重度、遷移先のキー |
| `get_operation` | `service`, `name` | 種別、HTTP メソッド、パラメータ、戻り値型。【変更】同名が複数あれば全バリエーション、Bound なら紐づき先の型と EntitySet |
| `build_odata_query` | `service`, `entity_set`, `select=None`, `filter=None`, `expand=None`, `top=None`, 【変更】`orderby=None`, `skip=None`, `count=False` | フィールド名を検証したうえでの相対 URL（例：`/A_BusinessPartner?$select=...`）。存在しない項目があれば候補付きでエラー |

### 出力例：`get_entity("API_BUSINESS_PARTNER", "A_BusinessPartner", fields=["BusinessPartner", "BusinessPartnerFullName"])`

```json
{
  "service": "API_BUSINESS_PARTNER",
  "entity_type": "A_BusinessPartnerType",
  "entity_sets": ["A_BusinessPartner"],
  "keys": ["BusinessPartner"],
  "properties": [
    {"name": "BusinessPartner", "type": "Edm.String", "max_length": 10, "nullable": false, "label": "Business Partner"},
    {"name": "BusinessPartnerFullName", "type": "Edm.String", "max_length": 81, "label": "..."}
  ],
  "navigation": [
    {"name": "to_BusinessPartnerAddress", "target": "A_BusinessPartnerAddressType", "multiplicity": "*"}
  ],
  "omitted_properties": 87
}
```

- `fields` で絞った場合は、省略したプロパティ数を `omitted_properties` として返す（全体像を AI に伝えるため）
- 【変更】`fields` に存在しない名前があれば、エラーにせず `unknown_fields`（候補付き）として一緒に返す
- 【変更】`entity_set` は `entity_sets`（リスト）に変更した（§8）
- 【変更】プロパティの型が ComplexType / EnumType の場合は `"type_kind": "complex"` / `"enum"` を付ける。AI はその型名で `get_entity` を呼べば中身を見られる

### 【変更】ComplexType / EnumType の出力例

```json
{"service": "...", "complex_type": "AddressType",
 "properties": [{"name": "Street", "type": "Edm.String"}, {"name": "City", "type": "Edm.String"}]}
```

```json
{"service": "...", "enum_type": "StatusType", "underlying_type": "Edm.Int32", "is_flags": false,
 "members": [{"name": "Open", "value": "0"}, {"name": "Closed", "value": "1"}]}
```

### 【変更】出力の上限

- 一覧系（`get_service_overview` の EntitySet 一覧、`fields` 未指定の `get_entity` のプロパティ）は `limit` 件（既定 100）で切る
- 切った場合は `truncated: true`、`total`、次の `next_offset` を返し、AI が `offset` を指定して続きを取れるようにする

```json
{"entity_sets": [...], "total": 312, "truncated": true, "next_offset": 100}
```

### 【変更】`search` の一致と並び順

- 大文字小文字を無視した部分一致。対象は名前とラベル
- 並び順：名前の完全一致 > 前方一致 > 部分一致 > ラベルのみ一致。同順位内は種別（エンティティ > 操作 > プロパティ）、名前順
- `limit` で切った場合も `total`（ヒット総数）を返す。AI はこれを見て `service` 指定やキーワード変更で絞り込める

### 【変更】`get_operation` の出力例（オーバーロードと Bound）

```json
{"service": "...", "name": "GetPrice", "variants": [
  {"kind": "function", "is_bound": false, "parameters": [{"name": "Material", "type": "Edm.String"}], "return_type": "Edm.Decimal"},
  {"kind": "function", "is_bound": false, "parameters": [{"name": "Material", "type": "Edm.String"}, {"name": "Customer", "type": "Edm.String"}], "return_type": "Edm.Decimal"}
]}
```

- Bound の場合は `"binding_type": "SalesOrderType"` と、その型を使う `"binding_entity_sets": ["SalesOrder"]` を返す（呼び出し URL が `/SalesOrder('1')/NS.Approve` の形になるため）

### 【変更】`build_odata_query` の検証ルール

| オプション | 検証内容 |
|---|---|
| `select` | 各項目が EntityType のプロパティに存在するか |
| `filter` | **簡易検証**。文字列リテラル（`'...'`）、数値、演算子（`eq` `ne` `gt` `ge` `lt` `le` `and` `or` `not` `in` `has`）、関数名（`contains` `startswith` `endswith` など、後ろに `(` が続く単語）、`true` `false` `null` を除いた識別子を項目名とみなして検証する。`to_Item/Material` のようなパスは各段を辿って検証する |
| `expand` | ナビゲーション名が存在するか。ネスト（`to_A/to_B`）は各段を検証 |
| `expand` のネストしたオプション（V4） | `_Item($select=Material,OrderQuantity)` のように展開先に付けた `$select` / `$filter` / `$orderby` / `$top` / `$expand` を、展開先の型に対して同じルールで検証する |
| `orderby` | 項目名が存在するか（`asc` / `desc` は許可） |
| `skip`, `top` | 0 以上の整数 |
| `count` | V4 は `$count=true`、V2 は `$inlinecount=allpages` に変換する |

- 引数の形：`select` / `expand` / `orderby` は `list[str]`。ネストした expand は `expand=["_Item($select=Material,OrderQuantity)"]` のように OData の書き方の文字列で受け取る
- URL はサービスルートを含まない相対パス。値は URL エンコードする

### エラー時の返し方

例外で落とさず、AI が次の手を打てる情報を返す。

```json
{"error": "entity not found: A_BusinesPartner", "did_you_mean": ["A_BusinessPartner"]}
```

【変更】`build_odata_query` で複数の項目が見つからない場合はまとめて返す。

```json
{"error": "unknown fields", "problems": [
  {"option": "$select", "field": "Qty", "did_you_mean": ["OrderQuantity"]},
  {"option": "$expand(_Item)/$select", "field": "Matrial", "did_you_mean": ["Material"]}
]}
```

## 10. 実装上の注意

- **stdio サーバーでは標準出力に何も書かない**（`print` 禁止）。ログは `logging` で標準エラー出力へ
- 型ヒントと docstring を必ず書く（MCP SDK はこれをツールのスキーマ・説明として AI に渡す）
- 解析ロジック（parser / repository / query）は MCP に依存させず、純粋な Python として単体テストできるようにする

## 11. 開発フェーズ

各フェーズの完了条件を満たしてから次に進む。【変更】V4 を先に、V2 を後にした。

### Phase 0：Hello MCP
- `uv init` でプロジェクト作成、`mcp[cli]` と `pytest` を追加
- 文字列を返すだけのツール `ping` を作る
- **完了条件**：MCP Inspector（`uv run mcp dev src/edmx_mcp/server.py`）で `ping` が呼べる

### Phase 1：V4 パーサー【変更】
- `models.py` と `parser.py`（V4 のみ）
- `tests/fixtures/` に V4 の小さな EDMX を手作りする。含めるもの：
  - EntityType 2 つ（ナビゲーションで接続）、EntitySet 2 つ（うち 1 つの型を共有する EntitySet をもう 1 つ）
  - Schema を 2 つ（型用と注釈用）
  - 外部 `Annotations` によるラベルとインラインのラベル、`Common` 以外のエイリアス名
  - `Capabilities.InsertRestrictions` 付きの EntitySet
  - ComplexType 1 つ、EnumType 1 つ
  - 同名 Function 2 つ（オーバーロード）、Bound Action 1 つ
- **完了条件**：キー、プロパティ、ラベル（両方の書き方）、ナビゲーションの遷移先と多重度、EntitySet の flags、ComplexType / EnumType、オーバーロードと Bound が正しく取れるテストが通る

### Phase 2：リポジトリと基本ツール
- `repository.py`（フォルダ読み込み、キャッシュと更新検知、名前解決、候補提示、壊れたファイル・重複ファイルの扱い）
- `list_services`, `get_service_overview`, `get_entity`, `get_navigation`（上限と offset を含む）
- **完了条件**：実物の V4 EDMX を `specs/` に置き、Inspector から必要な部分だけ取得できる。ファイルを差し替えると再起動なしで反映される

### Phase 3：V2 対応【変更】
- V2 の fixture を作り、`Association` によるナビゲーション解決、`sap:label`、EntitySet の `sap:creatable` 等、`FunctionImport` を解析
- **完了条件**：V4 と同じツールが V2 のファイルでも動く

### Phase 4：検索と URL 組み立て
- `search`, `get_operation`, `build_odata_query`
- **完了条件**：存在しないフィールドを `$select`・`$filter`・ネストした `$expand` の中に含めると、候補付きエラーが返る

### Phase 5：Claude Code への組み込みと評価
- Claude Code に登録して実際のタスクで使う

  ```bash
  claude mcp add -e EDMX_DIR=/絶対パス/edmx-mcp/specs edmx-spec -- uv --directory /絶対パス/edmx-mcp run python -m edmx_mcp.server
  ```

- 発表用に **MCP なし／ありの比較** を記録する

## 12. 評価方法（発表用）

【変更】今回の仕様レビューでは対象外とした（内容は元のまま）。

同じ依頼を MCP なし／ありで Claude Code に投げ、結果を比較する。

| 依頼例 | 見るポイント |
|---|---|
| 「ビジネスパートナーと住所を一緒に取得する OData の URL を書いて」 | ナビゲーション名・フィールド名が実在するか |
| 「受注明細の数量と単位を取得する Python コードを書いて」 | エンティティ名・キー・型が正しいか |
| 「このサービスで登録（POST）できるエンティティはどれ？」 | `sap:creatable` 等を根拠に答えられるか |

記録する項目：捏造された名前の数、修正に要したやり取りの回数、AI が読み込んだ仕様の量。

## 13. 発展課題（任意）

- **サンドボックス呼び出し**：Business Accelerator Hub のサンドボックスを API キー（環境変数で渡す）で呼ぶツールを追加し、「仕様を調べる → クエリを組み立てる → 実際に試す」を一気通貫にする
- **MCP Resources**：`edmx://{service}/{entity}` のような URI でエンティティ定義をリソースとして公開する
- **CAP 連携**：エンティティ定義から CDS の外部サービス定義の雛形を出力する
- **差分比較**：同じサービスの新旧 EDMX を比べ、追加・削除されたフィールドを返す
- 【変更】**`$filter` の完全な構文解析**：型の不一致（文字列項目に数値を比較など）まで検出する

## 14. Claude Code への作業指示

- この SPEC.md を正とし、フェーズ順に実装する。1 フェーズずつ完了条件を確認してから次へ進む
- 先にテスト（fixture とテストケース）を書き、それが通るように実装する
- 学習目的のプロジェクトなので、各フェーズの終わりに「何を実装したか」「新しく使った Python の機能は何か」を短く説明する
- 仕様と異なる判断をした場合は、SPEC.md も更新する
