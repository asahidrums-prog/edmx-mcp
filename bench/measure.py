"""「EDMX を grep で読む」と「このツールを使う」で、AI が読む量を比べる計測スクリプト。

使い方（specs/ に CE_SALESORDER_0001.edmx と API_BUSINESS_PARTNER.edmx を置いてから）:
    uv run python bench/measure.py specs

- grep 側: 実際に `grep -oP` を実行し、コマンド文字列と出力の文字数を数える
- ツール側: server.py のツール関数を呼び、MCP が返すのと同じ字下げなし JSON の文字数を数える
- トークンは 3.5 文字 = 1 トークンの概算（本物の AI を動かした数字ではない）
結果の読み方は docs/evaluation.md を参照。
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path

from edmx_mcp import server
from edmx_mcp.repository import Repository

SPECS = Path(sys.argv[1] if len(sys.argv) > 1 else "specs").resolve()
V4 = str(SPECS / "CE_SALESORDER_0001.edmx")
V2 = str(SPECS / "API_BUSINESS_PARTNER.edmx")
V2SO = str(SPECS / "API_SALES_ORDER_SRV.edmx")  # U2（移行）用。無ければ U2 は飛ばす
S4, S2, S2SO = "CE_SALESORDER_0001", "API_BUSINESS_PARTNER", "API_SALES_ORDER_SRV"


def tok(chars: int) -> int:
    return round(chars / 3.5)


def g(pattern: str, *files: str) -> int:
    """grep -oP を実行し、AI が読む量（コマンド＋出力）の文字数を返す。"""
    out = subprocess.run(["grep", "-ohP", pattern, *files], capture_output=True, text=True).stdout
    return len(f"grep -oP '{pattern}' " + " ".join(Path(f).name for f in files)) + len(out)


def t(tool_name: str, **args: object) -> int:
    """ツールを呼び、AI が読む量（呼び出し＋字下げなし JSON の結果）の文字数を返す。"""
    result = json.dumps(getattr(server, tool_name)(**args), ensure_ascii=False, separators=(",", ":"))
    return len(json.dumps({"name": tool_name, "input": args}, ensure_ascii=False)) + len(result)


def assoc(nav: str) -> str:
    text = Path(V2).read_text()
    return re.search(r'<NavigationProperty Name="%s" Relationship="[^".]+\.([^"]+)"' % nav, text).group(1)


def computed(type_name: str) -> str:
    return r'Target="SAP__self\.%s/\w+">(?:(?!</Annotations>).)*?SAP__core\.Computed"' % type_name


Q1 = dict(service=S4, entity_set="SalesOrder", select=["SalesOrder", "SoldToParty"], filter="SoldToParty eq '17100001'",
          expand=["_Item($select=SalesOrderItem,Product)"], orderby=["SalesOrder desc"], top=10, count=True)
Q4 = dict(service=S2, entity_set="A_BusinessPartner",
          select=["BusinessPartner", "BusinessPartnerFullName", "to_BusinessPartnerAddress/CityName"],
          expand=["to_BusinessPartnerAddress"], top=10)
CODE_NAMES = ["SalesOrder", "SoldToParty", "SalesOrderDate", "TotalNetAmount", "TransactionCurrency", "Material",
              "RequestedQuantity"]

HEAD = ["SalesOrder", "SoldToParty", "SalesOrderDate", "TotalNetAmount", "TransactionCurrency", "LastChangeDate"]
ITEM = ["SalesOrderItem", "Material", "RequestedQuantity", "RequestedQuantityUnit"]
Q2 = dict(service=S4, entity_set="SalesOrder", filter="SoldToParty eq '17100001'", top=10, count=True)

CASES = [
    # (id, 説明, grep の手順, ツールの手順)
    ("P1", "V4 受注＋明細の URL 作成",
     lambda: [g(r'<EntitySet Name="[^"]+" EntityType="[^"]+"', V4),
              g(r'<EntityType Name="SalesOrder_Type">.*?</EntityType>', V4),
              g(r'<EntityType Name="SalesOrderItem_Type">.*?</EntityType>', V4)],
     lambda: [t("search", keyword="sold-to", service=S4), t("search", keyword="product", service=S4),
              t("get_entity", service=S4, entity="SalesOrderItem", fields=["Product"]),
              t("build_odata_query", **Q1)]),
    ("P2", "V4 明細の登録・更新・削除の可否",
     lambda: [g(r'<Annotations Target="SAP__self.Container/SalesOrderItem">.*?</Annotations>', V4)],
     lambda: [t("get_entity", service=S4, entity="SalesOrderItem", fields=["SalesOrderItem"], include_flags=True)]),
    ("P3", "V4 アクションのパラメータ",
     lambda: [g(r'<Action Name="UpdatePrices".*?</Action>', V4)],
     lambda: [t("get_operation", service=S4, name="UpdatePrices")]),
    ("P4", "V2 取引先＋住所の URL 作成",
     lambda: [g(r'<EntityType Name="A_BusinessPartnerType".*?</EntityType>', V2),
              g(r'<Association Name="%s".*?</Association>' % assoc("to_BusinessPartnerAddress"), V2),
              g(r'<EntityType Name="A_BusinessPartnerAddressType".*?</EntityType>', V2)],
     lambda: [t("get_navigation", service=S2, entity="A_BusinessPartner", names=["to_BusinessPartnerAddress"]),
              t("get_entity", service=S2, entity="A_BusinessPartnerAddress", fields=["CityName"]),
              t("build_odata_query", **Q4)]),
    ("P5", "V2 打ち間違いの修正",
     lambda: [g(r'Name="BusinessPartnerName"', V2), g(r'Name="[^"]*CityNam[^"]*"', V2),
              g(r'<NavigationProperty Name="to_BusinessPartnerAddres[^"]*"', V2)],
     lambda: [t("build_odata_query", service=S2, entity_set="A_BusinessPartner",
                select=["BusinessPartnerName", "to_BusinessPartnerAddress/CityNam"], expand=["to_BusinessPartnerAddres"]),
              t("build_odata_query", service=S2, entity_set="A_BusinessPartner",
                select=["BusinessPartnerName", "to_BusinessPartnerAddress/CityName"], expand=["to_BusinessPartnerAddress"])]),
    ("U1", "受注（ヘッダー＋明細）を登録する POST の中身",
     lambda: [g(r'<EntityType Name="SalesOrder_Type">.*?</EntityType>', V4),
              g(r'<Annotations Target="SAP__self.Container/SalesOrder">.*?</Annotations>', V4),
              g(computed("SalesOrder_Type"), V4),
              g(r'<EntityType Name="SalesOrderItem_Type">.*?</EntityType>', V4),
              g(computed("SalesOrderItem_Type"), V4)],
     lambda: [t("get_entity", service=S4, entity="SalesOrder", writable="create"),
              t("get_entity", service=S4, entity="SalesOrderItem", writable="create")]),
    ("U2", "V2 の受注取得 URL を V4 に書き換える（名前の対応表つき）",
     lambda: [g(r'<EntityType Name="SalesOrder_Type">.*?</EntityType>', V4),
              g(r'<EntityType Name="SalesOrderItem_Type">.*?</EntityType>', V4),
              g(r'<Property Name="(Material|RequestedQuantityUnit|LastChangeDate)"[^>]*>', V2SO),
              g(r'Target="SAP__self\.SalesOrder(Item)?_Type/\w+">(?:(?!</Annotations>).)*?Label" String="(Requested Qty Unit|Changed On[^"]*|Material|Product)"', V4)],
     lambda: [t("build_odata_query", **Q2, select=HEAD, expand=["to_Item($select=" + ",".join(ITEM) + ")"]),
              t("build_odata_query", **Q2, select=HEAD, expand=["_Item($select=" + ",".join(ITEM) + ")"]),
              t("get_entity", service=S2SO, entity="A_SalesOrderItem", fields=["Material", "RequestedQuantityUnit"]),
              t("search", keyword="product", service=S4),
              t("get_entity", service=S4, entity="SalesOrderItem",
                fields=["Product", "RequestedQuantitySAPUnit", "RequestedQuantityISOUnit"]),
              t("build_odata_query", **Q2,
                select=["SalesOrder", "SoldToParty", "SalesOrderDate", "TotalNetAmount", "TransactionCurrency",
                        "LastChangeDateTime"],
                expand=["_Item($select=SalesOrderItem,Product,RequestedQuantity,RequestedQuantitySAPUnit)"])]),
    ("U3", "明細の UpdatePrices を呼ぶ URL",
     lambda: [g(r'<Action Name="UpdatePrices".*?</Action>', V4),
              g(r'<Schema [^>]*>', V4),
              g(r'<EntityType Name="SalesOrderItem_Type"><Key>.*?</Key>', V4)],
     lambda: [t("get_operation", service=S4, name="UpdatePrices")]),
    ("U4", "既存コードの項目名チェック（7 個中 1 個が誤り）",
     lambda: [g(r'<Property Name="%s"[^>]*>' % n, V4) for n in CODE_NAMES],
     lambda: [t("build_odata_query", service=S4, entity_set="SalesOrder",
                select=["SalesOrder", "SoldToParty", "SalesOrderDate", "TotalNetAmount", "TransactionCurrency"],
                expand=["_Item($select=Material,RequestedQuantity)"])]),
    ("U5", "与信（credit）の情報はどの API・どの項目か",
     lambda: [g(r'<(EntityType|Property) Name="[^"]*"[^>]*sap:label="[^"]*[Cc]redit[^"]*"', V2),
              g(r'Target="[^"]*"><Annotation Term="SAP__common.Label" String="[^"]*[Cc]redit[^"]*"', V4)],
     lambda: [t("search", keyword="credit")]),
]


def main() -> None:
    server._repo = Repository(SPECS)
    defs = asyncio.run(server.mcp.list_tools())
    defs_chars = len(json.dumps([d.model_dump(exclude_none=True) for d in defs], ensure_ascii=False))
    print("| ID | ケース | grep（回数） | ツール（回数） |")
    print("|---|---|---|---|")
    total_g = total_t = 0
    for cid, desc, grep_steps, tool_steps in CASES:
        if cid == "U2" and not Path(V2SO).exists():
            print(f"| {cid} | {desc} | （API_SALES_ORDER_SRV.edmx が無いので省略） | |")
            continue
        gs, ts = grep_steps(), tool_steps()
        total_g += tok(sum(gs))
        total_t += tok(sum(ts))
        print(f"| {cid} | {desc} | {tok(sum(gs)):,}（{len(gs)}） | {tok(sum(ts)):,}（{len(ts)}） |")
    print(f"| 合計 | | {total_g:,} | {total_t:,} |")
    print(f"\nツールの説明文（登録しておくだけで毎回かかる分）: 約 {tok(defs_chars):,} トークン")


if __name__ == "__main__":
    main()
