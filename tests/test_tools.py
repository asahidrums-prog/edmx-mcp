"""server.py のツールのテスト。MCP は起動せず、関数として直接呼ぶ。"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from edmx_mcp import server
from edmx_mcp.repository import Repository


@pytest.fixture(autouse=True)
def use_fixture_repo(tmp_path: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shutil.copy(fixtures_dir / "v4_sales.edmx", tmp_path / "SALES.edmx")
    monkeypatch.setattr(server, "_repo", Repository(tmp_path))
    return tmp_path


def test_ping_returns_pong() -> None:
    assert server.ping() == "pong"


# ---------------------------------------------------------------- list_services


def test_list_services() -> None:
    result = server.list_services()
    assert result["services"] == [
        {"name": "SALES", "odata_version": "4.0", "entity_sets": 3, "file": "SALES.edmx"}
    ]


def test_list_services_shows_errors(use_fixture_repo: Path) -> None:
    (use_fixture_repo / "BROKEN.edmx").write_text("<html/>")
    services = {s["name"]: s for s in server.list_services()["services"]}
    assert "error" in services["BROKEN"]


# ---------------------------------------------------------------- get_service_overview


def test_service_overview() -> None:
    result = server.get_service_overview("sales")
    assert result["service"] == "SALES"
    archive = next(s for s in result["entity_sets"] if s["name"] == "SalesOrderArchive")
    assert archive == {
        "name": "SalesOrderArchive",
        "entity_type": "SalesOrderType",
        "label": "Archived Sales Orders",
        "flags": {"creatable": False, "updatable": False, "deletable": False},
    }
    assert result["operations"] == ["Approve", "GetPrice"]
    assert result["complex_types"] == ["AddressType"]
    assert result["enum_types"] == ["StatusType"]
    assert result["total"] == 3
    assert "truncated" not in result


def test_service_overview_pagination() -> None:
    first = server.get_service_overview("SALES", limit=2)
    assert len(first["entity_sets"]) == 2
    assert (first["total"], first["truncated"], first["next_offset"]) == (3, True, 2)
    rest = server.get_service_overview("SALES", offset=2, limit=2)
    assert len(rest["entity_sets"]) == 1
    assert "truncated" not in rest


def test_unknown_service_returns_error_with_candidates() -> None:
    assert server.get_service_overview("SALE") == {"error": "service not found: SALE", "did_you_mean": ["SALES"]}


# ---------------------------------------------------------------- get_entity


def test_get_entity_with_fields() -> None:
    result = server.get_entity("SALES", "SalesOrder", fields=["SalesOrder", "customer"])
    assert result == {
        "service": "SALES",
        "entity_type": "SalesOrderType",
        "entity_sets": ["SalesOrder", "SalesOrderArchive"],
        "label": "Sales Order Header",
        "keys": ["SalesOrder"],
        "properties": [
            {"name": "SalesOrder", "type": "Edm.String", "max_length": 10, "nullable": False, "label": "Sales Order"},
            {"name": "Customer", "type": "Edm.String", "max_length": 10, "label": "Sold-to Party"},
        ],
        "navigation": [{"name": "_Item", "target": "SalesOrderItemType", "multiplicity": "*"}],
        "omitted_properties": 4,
    }


def test_get_entity_reports_unknown_fields() -> None:
    result = server.get_entity("SALES", "SalesOrder", fields=["Custmer"])
    assert result["unknown_fields"] == [{"field": "Custmer", "did_you_mean": ["Customer"]}]


def test_get_entity_flags_only_when_asked() -> None:
    plain = server.get_entity("SALES", "SalesOrder", fields=["TotalNetAmount"])
    assert "flags" not in plain["properties"][0]
    flagged = server.get_entity("SALES", "SalesOrderArchive", fields=["TotalNetAmount"], include_flags=True)
    assert flagged["properties"][0]["flags"] == {"creatable": False, "updatable": False}
    assert flagged["entity_set_flags"] == {"creatable": False, "updatable": False, "deletable": False}


def test_get_entity_marks_complex_and_enum_types() -> None:
    props = {p["name"]: p for p in server.get_entity("SALES", "SalesOrderType")["properties"]}
    assert props["Status"]["type_kind"] == "enum"
    assert props["ShipToAddress"]["type_kind"] == "complex"
    assert props["Tags"]["collection"] is True


def test_get_entity_paginates_properties() -> None:
    result = server.get_entity("SALES", "SalesOrder", limit=2)
    assert [p["name"] for p in result["properties"]] == ["SalesOrder", "Customer"]
    assert (result["total"], result["truncated"], result["next_offset"]) == (6, True, 2)


def test_get_entity_complex_type() -> None:
    assert server.get_entity("SALES", "AddressType") == {
        "service": "SALES",
        "complex_type": "AddressType",
        "properties": [
            {"name": "Street", "type": "Edm.String", "max_length": 60},
            {"name": "City", "type": "Edm.String", "max_length": 40},
        ],
    }


def test_get_entity_enum_type() -> None:
    assert server.get_entity("SALES", "StatusType") == {
        "service": "SALES",
        "enum_type": "StatusType",
        "underlying_type": "Edm.Int32",
        "is_flags": False,
        "members": [{"name": "Open", "value": "0", "label": "Open"}, {"name": "Closed", "value": "1"}],
    }


def test_get_entity_not_found() -> None:
    result = server.get_entity("SALES", "SalesOder")
    assert result["error"] == "entity not found: SalesOder"
    assert "SalesOrder" in result["did_you_mean"]


# ---------------------------------------------------------------- get_navigation


def test_get_navigation() -> None:
    assert server.get_navigation("SALES", "SalesOrderItem") == {
        "service": "SALES",
        "entity_type": "SalesOrderItemType",
        "navigation": [
            {
                "name": "_SalesOrder",
                "target": "SalesOrderType",
                "multiplicity": "1",
                "target_keys": ["SalesOrder"],
                "target_entity_sets": ["SalesOrder", "SalesOrderArchive"],
            }
        ],
    }


# ---------------------------------------------------------------- V2 でも同じツールが動く（Phase 3）


@pytest.fixture
def with_v2(use_fixture_repo: Path, fixtures_dir: Path) -> None:
    shutil.copy(fixtures_dir / "v2_partner.edmx", use_fixture_repo / "API_BUSINESS_PARTNER.edmx")


@pytest.mark.usefixtures("with_v2")
def test_v2_list_services() -> None:
    versions = {s["name"]: s["odata_version"] for s in server.list_services()["services"]}
    assert versions == {"API_BUSINESS_PARTNER": "2.0", "SALES": "4.0"}


@pytest.mark.usefixtures("with_v2")
def test_v2_get_entity() -> None:
    result = server.get_entity("API_BUSINESS_PARTNER", "A_BusinessPartner", fields=["BusinessPartner"])
    assert result["entity_type"] == "A_BusinessPartnerType"
    assert result["properties"] == [
        {"name": "BusinessPartner", "type": "Edm.String", "max_length": 10, "nullable": False, "label": "Business Partner"}
    ]
    assert result["navigation"] == [
        {"name": "to_BusinessPartnerAddress", "target": "A_BusinessPartnerAddressType", "multiplicity": "*"}
    ]


@pytest.mark.usefixtures("with_v2")
def test_v2_overview_flags() -> None:
    sets = {s["name"]: s for s in server.get_service_overview("API_BUSINESS_PARTNER")["entity_sets"]}
    assert sets["A_BusinessPartnerAddress"]["flags"] == {"creatable": False, "updatable": True, "deletable": False}


@pytest.mark.usefixtures("with_v2")
def test_v2_get_navigation() -> None:
    (nav,) = server.get_navigation("API_BUSINESS_PARTNER", "A_BusinessPartner")["navigation"]
    assert nav["target_keys"] == ["BusinessPartner", "AddressID"]
    assert nav["target_entity_sets"] == ["A_BusinessPartnerAddress"]


# ---------------------------------------------------------------- Phase 4: search / get_operation / build_odata_query


def test_search_tool() -> None:
    result = server.search("quantity")
    assert result["total"] == 2
    assert result["hits"][0] == {
        "kind": "property",
        "name": "OrderQuantity",
        "service": "SALES",
        "parent": "SalesOrderItemType",
        "label": "Order Quantity",
    }


def test_search_tool_unknown_service() -> None:
    assert server.search("x", service="NOPE")["error"] == "service not found: NOPE"


def test_get_operation_overloads() -> None:
    result = server.get_operation("SALES", "getprice")
    assert result["name"] == "GetPrice"
    assert [len(v["parameters"]) for v in result["variants"]] == [1, 2]
    assert result["variants"][0] == {
        "kind": "function",
        "http_method": "GET",
        "parameters": [{"name": "Material", "type": "Edm.String", "nullable": False}],
        "return_type": "Edm.Decimal",
        "requests": [{"method": "GET", "path": "/GetPrice(Material='{Material}')"}],
    }
    assert result["variants"][1]["requests"][0]["path"] == "/GetPrice(Material='{Material}',Customer='{Customer}')"


def test_get_operation_bound_action() -> None:
    (variant,) = server.get_operation("SALES", "Approve")["variants"]
    assert variant["is_bound"] is True
    assert variant["binding_type"] == "SalesOrderType"
    assert variant["binding_entity_sets"] == ["SalesOrder", "SalesOrderArchive"]


def test_get_operation_not_found() -> None:
    assert server.get_operation("SALES", "Aprove") == {
        "error": "operation not found: Aprove",
        "did_you_mean": ["Approve"],
    }


def test_build_odata_query_tool() -> None:
    assert server.build_odata_query("SALES", "salesorder", select=["SalesOrder"], top=1) == {
        "service": "SALES",
        "entity_set": "SalesOrder",
        "url": "/SalesOrder?$select=SalesOrder&$top=1",
    }


def test_build_odata_query_tool_reports_unknown_fields() -> None:
    result = server.build_odata_query("SALES", "SalesOrder", select=["Qty"], expand=["_Item($select=Matrial)"])
    assert result == {
        "error": "unknown fields",
        "problems": [
            {"option": "$select", "field": "Qty", "did_you_mean": []},
            {"option": "$expand(_Item)/$select", "field": "Matrial", "did_you_mean": ["Material"]},
        ],
    }


def test_build_odata_query_tool_ambiguous_entity_set() -> None:
    result = server.build_odata_query("SALES", "SalesOrderType")
    assert result == {
        "error": "entity set not found: SalesOrderType",
        "did_you_mean": ["SalesOrder", "SalesOrderArchive"],
    }


# ---------------------------------------------------------------- 読む量を減らす工夫


def test_get_navigation_filtered_by_names() -> None:
    result = server.get_navigation("SALES", "SalesOrderItem", names=["_salesorder", "_SalesOrdr"])
    assert [n["name"] for n in result["navigation"]] == ["_SalesOrder"]
    assert result["unknown_navigation"] == [{"navigation": "_SalesOrdr", "did_you_mean": ["_SalesOrder"]}]


def test_mcp_returns_one_compact_json_text() -> None:
    """AI には字下げなしの JSON 文字列 1 つだけを返し、structuredContent は付けない。"""
    import asyncio
    import json

    res = asyncio.run(server.mcp.call_tool("get_entity", {"service": "SALES", "entity": "AddressType"}))
    assert len(res.content) == 1
    text = res.content[0].text
    assert "\n" not in text and ", " not in text
    assert json.loads(text)["complex_type"] == "AddressType"
    assert res.structured_content is None


# ---------------------------------------------------------------- 使う場面に合わせた追加（POST の中身・操作の呼び出し）


def test_get_entity_returns_create_and_update_rules() -> None:
    result = server.get_entity("SALES", "SalesOrder", fields=["SalesOrder"], include_flags=True)
    assert result["required_on_create"] == ["Customer"]
    assert result["non_updatable"] == ["Customer", "Status"]
    assert result["navigation_insertable"] == {"_Item": True}
    plain = server.get_entity("SALES", "SalesOrder", fields=["SalesOrder"])
    assert "required_on_create" not in plain


def test_bound_action_request_path_per_entity_set() -> None:
    (variant,) = server.get_operation("SALES", "Approve")["variants"]
    assert variant["requests"] == [
        {
            "method": "POST",
            "path": "/SalesOrder(SalesOrder='{SalesOrder}')/com.example.sales.Approve",
            "body": {"Comment": "<Edm.String>"},
        },
        {
            "method": "POST",
            "path": "/SalesOrderArchive(SalesOrder='{SalesOrder}')/com.example.sales.Approve",
            "body": {"Comment": "<Edm.String>"},
        },
    ]


@pytest.mark.usefixtures("with_v2")
def test_v2_function_import_request_uses_query_string() -> None:
    (variant,) = server.get_operation("API_BUSINESS_PARTNER", "ReleaseBusinessPartner")["variants"]
    assert variant["requests"] == [
        {"method": "POST", "path": "/ReleaseBusinessPartner?BusinessPartner='{BusinessPartner}'"}
    ]


def test_bound_action_on_contained_type_goes_through_parent(use_fixture_repo: Path) -> None:
    """紐づく型に EntitySet がない（ContainsTarget）とき、親の EntitySet から辿るパスを返す。"""
    (use_fixture_repo / "CONTAINED.edmx").write_text(
        """<edmx:Edmx xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx" Version="4.0"><edmx:DataServices>
        <Schema xmlns="http://docs.oasis-open.org/odata/ns/edm" Namespace="ns">
          <EntityType Name="Item"><Key><PropertyRef Name="Id"/></Key><Property Name="Id" Type="Edm.Int32"/>
            <NavigationProperty Name="_Config" Type="ns.Config" ContainsTarget="true"/></EntityType>
          <EntityType Name="Config"><Key><PropertyRef Name="No"/></Key><Property Name="No" Type="Edm.String"/></EntityType>
          <Action Name="Recalc" IsBound="true"><Parameter Name="_it" Type="ns.Config"/></Action>
          <EntityContainer Name="C"><EntitySet Name="Items" EntityType="ns.Item"/></EntityContainer>
        </Schema></edmx:DataServices></edmx:Edmx>"""
    )
    (variant,) = server.get_operation("CONTAINED", "Recalc")["variants"]
    assert variant["requests"] == [{"method": "POST", "path": "/Items(Id={Id})/_Config/ns.Recalc"}]


def test_get_entity_writable_create_and_update() -> None:
    created = server.get_entity("SALES", "SalesOrder", writable="create")
    names = [p["name"] for p in created["properties"]]
    assert "TotalNetAmount" not in names  # Core.Computed なので登録時に送らない
    assert created["required_on_create"] == ["Customer"]
    assert created["navigation_insertable"] == {"_Item": True}
    assert created["omitted_properties"] == 6 - len(names)
    updated = server.get_entity("SALES", "SalesOrder", writable="update")
    assert {"SalesOrder", "Customer", "Status", "TotalNetAmount"}.isdisjoint(p["name"] for p in updated["properties"])
    assert server.get_entity("SALES", "SalesOrder", writable="delete")["error"].startswith("writable must be")
