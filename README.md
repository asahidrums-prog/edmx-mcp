# edmx-mcp

SAP Business Accelerator Hub からダウンロードした OData の EDMX（サービスメタデータ）を解析し、
AI コーディングエージェントが **必要な部分だけ** を取得できるようにする MCP サーバー。

- OData V4 / V2 の両方に対応
- エンティティ名・項目名を EDMX と照合してから OData クエリ URL を組み立てるので、名前の捏造を防げる
- 初めて使う人向けの手順は [docs/guide.html](docs/guide.html)（ブラウザで開く）
- grep で直接読む場合との比較は [docs/evaluation.md](docs/evaluation.md)
- 仕様は [SPEC.md](SPEC.md)、仕様レビューでの決定は [docs/decisions.md](docs/decisions.md)

## セットアップ

[uv](https://docs.astral.sh/uv/) が必要です。

```bash
git clone https://github.com/asahidrums-prog/edmx-mcp.git
cd edmx-mcp
uv sync
```

### EDMX を置く

SAP の EDMX は再配布できないので、各自ダウンロードして `specs/` に置いてください（`specs/` は Git 管理外です）。

1. [SAP Business Accelerator Hub](https://api.sap.com/) で API（例: Business Partner）を開く
2. API Specification から EDMX をダウンロードする
3. `specs/API_BUSINESS_PARTNER.edmx` のように保存する

**サービス名はファイル名（拡張子なし）** になります。対象の拡張子は `.edmx` と `.xml` です。
ファイルを差し替えると、サーバーを再起動しなくても次の呼び出しで反映されます。

別のフォルダを使う場合は、環境変数 `EDMX_DIR` で指定します（既定は `./specs`）。

## Claude Code に登録する

```bash
claude mcp add -e EDMX_DIR=/絶対パス/edmx-mcp/specs edmx-spec -- uv --directory /絶対パス/edmx-mcp run python -m edmx_mcp.server
```

## MCP Inspector で試す

```bash
EDMX_DIR=./specs uv run mcp dev src/edmx_mcp/server.py
```

## ツール

すべて読み取り専用です。

| ツール | 用途 |
|---|---|
| `list_services` | 読み込めるサービスの一覧（名前、OData バージョン、EntitySet 数） |
| `get_service_overview` | EntitySet と型・ラベル・登録/更新/削除の可否、操作名の一覧 |
| `search` | 名前とラベルからエンティティ・項目・操作を探す |
| `get_entity` | キー・項目・ナビゲーション（`fields` で必要な項目だけ）。`writable="create"`/`"update"` で登録・更新に送ってよい項目と必須項目。ComplexType / EnumType も可 |
| `get_navigation` | ナビゲーションの遷移先・多重度・遷移先のキー（`names` で必要なものだけ） |
| `get_operation` | Action / Function / FunctionImport の HTTP メソッド・パラメータ・戻り値と、そのまま使える呼び出しパス |
| `build_odata_query` | 項目名を検証したうえで `$select` `$filter` `$expand` などを含む相対 URL を作る |

存在しない名前を渡すと、例外で止まらずに候補付きで返します。

```json
{"error": "entity not found: A_BusinesPartner", "did_you_mean": ["A_BusinessPartner"]}
```

## 開発

```bash
uv run pytest
```

| ファイル | 役割 |
|---|---|
| `src/edmx_mcp/models.py` | データの形（dataclass） |
| `src/edmx_mcp/parser.py` | EDMX（XML）→ models（V4 / V2） |
| `src/edmx_mcp/repository.py` | フォルダ管理・キャッシュ・名前解決 |
| `src/edmx_mcp/query.py` | 検索・URL 組み立て |
| `src/edmx_mcp/server.py` | MCP の窓口（このファイルだけが MCP SDK に依存） |

テストには自作の小さな EDMX（`tests/fixtures/`）を使っています。
