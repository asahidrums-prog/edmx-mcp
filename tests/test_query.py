"""query.py のテスト：検索と URL 組み立て（Phase 4）。"""

from __future__ import annotations

import pytest

from edmx_mcp.models import Service
from edmx_mcp.query import QueryValidationError, build_odata_query, extract_filter_fields, search


# ---------------------------------------------------------------- search


def test_search_ranks_exact_name_first(v4_service: Service) -> None:
    hits, total = search([v4_service], "salesorder")
    first = hits[0]
    assert (first.kind, first.name) == ("entity", "SalesOrderType")
    assert first.entity_sets == ["SalesOrder", "SalesOrderArchive"]
    assert total == len(hits)


def test_search_partial_match_and_order(v4_service: Service) -> None:
    hits, _ = search([v4_service], "quantity")
    assert [(h.kind, h.name, h.parent) for h in hits] == [
        ("property", "OrderQuantity", "SalesOrderItemType"),
        ("property", "OrderQuantityUnit", "SalesOrderItemType"),
    ]
    assert hits[0].label == "Order Quantity"


def test_search_finds_by_label_only(v4_service: Service) -> None:
    hits, _ = search([v4_service], "sold-to")
    assert [(h.kind, h.name, h.score) for h in hits] == [("property", "Customer", 40)]


def test_search_limit_and_total(v4_service: Service) -> None:
    hits, total = search([v4_service], "sales", limit=2)
    assert len(hits) == 2
    assert total > 2


def test_search_finds_operations(v4_service: Service) -> None:
    hits, _ = search([v4_service], "approve")
    assert [(h.kind, h.name) for h in hits] == [("operation", "Approve")]


def test_search_across_services(v4_service: Service, v2_service: Service) -> None:
    hits, _ = search([v4_service, v2_service], "city")
    assert {(h.service, h.name) for h in hits} == {("v4_sales", "City"), ("v2_partner", "CityName")}


# ---------------------------------------------------------------- $filter の項目名抽出


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("Customer eq '1000'", ["Customer"]),
        ("Customer eq 'SalesOrder' and SalesOrder ne 'it''s'", ["Customer", "SalesOrder"]),
        ("contains(Customer,'ABC') or startswith(SalesOrder, '1')", ["Customer", "SalesOrder"]),
        ("TotalNetAmount gt 100.5 and Status eq SAP__self.StatusType'Open'", ["TotalNetAmount", "Status"]),
        ("CreationDate ge datetime'2024-01-01T00:00:00' and not (Flag eq true)", ["CreationDate", "Flag"]),
        ("ShipToAddress/City eq 'Tokyo'", ["ShipToAddress/City"]),
        ("Plant in ('1010','1020') and Amount eq null", ["Plant", "Amount"]),
    ],
)
def test_extract_filter_fields(expr: str, expected: list[str]) -> None:
    assert [f.path for f in extract_filter_fields(expr)] == expected


def test_extract_filter_fields_lambda() -> None:
    fields = extract_filter_fields("_Item/any(i: i/Material eq 'X' and i/Plant eq '1')")
    assert [(f.path, f.lambda_of) for f in fields] == [("_Item", None), ("Material", "_Item"), ("Plant", "_Item")]


# ---------------------------------------------------------------- build_odata_query


def test_build_basic_query(v4_service: Service) -> None:
    url = build_odata_query(v4_service, v4_service.entity_sets["SalesOrder"], select=["SalesOrder", "Customer"], top=10)
    assert url == "/SalesOrder?$select=SalesOrder,Customer&$top=10"


def test_build_full_query_order_and_encoding(v4_service: Service) -> None:
    url = build_odata_query(
        v4_service,
        v4_service.entity_sets["SalesOrder"],
        select=["SalesOrder"],
        filter="Customer eq '1000'",
        expand=["_Item($select=Material,OrderQuantity;$filter=Plant eq '1010')"],
        orderby=["SalesOrder desc"],
        top=5,
        skip=10,
        count=True,
    )
    assert url == (
        "/SalesOrder?$select=SalesOrder"
        "&$filter=Customer%20eq%20'1000'"
        "&$expand=_Item($select=Material,OrderQuantity;$filter=Plant%20eq%20'1010')"
        "&$orderby=SalesOrder%20desc"
        "&$top=5&$skip=10&$count=true"
    )


def test_build_v2_count_uses_inlinecount(v2_service: Service) -> None:
    url = build_odata_query(v2_service, v2_service.entity_sets["A_BusinessPartner"], count=True)
    assert url == "/A_BusinessPartner?$inlinecount=allpages"


def _problems(exc: pytest.ExceptionInfo[QueryValidationError]) -> list[dict]:
    return exc.value.problems


def test_unknown_select_field(v4_service: Service) -> None:
    with pytest.raises(QueryValidationError) as exc:
        build_odata_query(v4_service, v4_service.entity_sets["SalesOrder"], select=["Custmer"])
    assert _problems(exc) == [{"option": "$select", "field": "Custmer", "did_you_mean": ["Customer"]}]


def test_select_path_into_complex_type(v4_service: Service) -> None:
    es = v4_service.entity_sets["SalesOrder"]
    assert build_odata_query(v4_service, es, select=["ShipToAddress/City"]) == "/SalesOrder?$select=ShipToAddress/City"
    with pytest.raises(QueryValidationError) as exc:
        build_odata_query(v4_service, es, select=["ShipToAddress/Town"])
    assert _problems(exc)[0]["field"] == "ShipToAddress/Town"


def test_unknown_filter_field_ignores_string_literals(v4_service: Service) -> None:
    with pytest.raises(QueryValidationError) as exc:
        build_odata_query(
            v4_service, v4_service.entity_sets["SalesOrder"], filter="Custmer eq '1' and SalesOrder eq 'Custmer'"
        )
    assert _problems(exc) == [{"option": "$filter", "field": "Custmer", "did_you_mean": ["Customer"]}]


def test_filter_lambda_checks_target_type(v4_service: Service) -> None:
    es = v4_service.entity_sets["SalesOrder"]
    build_odata_query(v4_service, es, filter="_Item/any(i: i/Material eq 'X')")
    with pytest.raises(QueryValidationError) as exc:
        build_odata_query(v4_service, es, filter="_Item/any(i: i/Matrial eq 'X')")
    assert _problems(exc) == [{"option": "$filter", "field": "Matrial", "did_you_mean": ["Material"]}]


def test_unknown_navigation_in_expand(v4_service: Service) -> None:
    with pytest.raises(QueryValidationError) as exc:
        build_odata_query(v4_service, v4_service.entity_sets["SalesOrder"], expand=["_Items"])
    assert _problems(exc) == [{"option": "$expand", "field": "_Items", "did_you_mean": ["_Item"]}]


def test_nested_expand_options_are_checked_against_target(v4_service: Service) -> None:
    with pytest.raises(QueryValidationError) as exc:
        build_odata_query(
            v4_service,
            v4_service.entity_sets["SalesOrder"],
            expand=["_Item($select=Matrial;$filter=Plnt eq '1';$expand=_SalesOrder($select=Custmer))"],
        )
    assert _problems(exc) == [
        {"option": "$expand(_Item)/$select", "field": "Matrial", "did_you_mean": ["Material"]},
        {"option": "$expand(_Item)/$filter", "field": "Plnt", "did_you_mean": ["Plant"]},
        {"option": "$expand(_Item)/$expand(_SalesOrder)/$select", "field": "Custmer", "did_you_mean": ["Customer"]},
    ]


def test_expand_path_v2(v2_service: Service) -> None:
    url = build_odata_query(
        v2_service, v2_service.entity_sets["A_BusinessPartner"], expand=["to_BusinessPartnerAddress"],
        select=["BusinessPartner", "to_BusinessPartnerAddress/CityName"],
    )
    assert url == (
        "/A_BusinessPartner?$select=BusinessPartner,to_BusinessPartnerAddress/CityName"
        "&$expand=to_BusinessPartnerAddress"
    )


def test_orderby_validation(v4_service: Service) -> None:
    with pytest.raises(QueryValidationError) as exc:
        build_odata_query(v4_service, v4_service.entity_sets["SalesOrder"], orderby=["Custmer asc"])
    assert _problems(exc)[0]["option"] == "$orderby"


def test_negative_top_and_skip(v4_service: Service) -> None:
    with pytest.raises(QueryValidationError) as exc:
        build_odata_query(v4_service, v4_service.entity_sets["SalesOrder"], top=-1, skip=-5)
    assert [p["option"] for p in _problems(exc)] == ["$top", "$skip"]
