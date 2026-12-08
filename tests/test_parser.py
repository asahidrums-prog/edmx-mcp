"""parser.py のテスト。V4 は Phase 1、V2 は Phase 3。"""

from __future__ import annotations

import pytest

from edmx_mcp.models import Service
from edmx_mcp.parser import EdmxParseError, parse_edmx_string


# ---------------------------------------------------------------- V4: 基本


def test_v4_service_basics(v4_service: Service) -> None:
    assert v4_service.name == "v4_sales"
    assert v4_service.file == "v4_sales.edmx"
    assert v4_service.odata_version == "4.0"
    # Schema が 2 つあっても両方の名前空間が入る
    assert v4_service.namespaces == ["com.example.sales", "com.example.sales.annotations"]


def test_v4_keys_and_properties(v4_service: Service) -> None:
    order = v4_service.entity_types["SalesOrderType"]
    assert order.keys == ["SalesOrder"]

    so = order.property("SalesOrder")
    assert so is not None
    assert so.type == "Edm.String"
    assert so.nullable is False
    assert so.max_length == 10

    item = v4_service.entity_types["SalesOrderItemType"]
    assert item.keys == ["SalesOrder", "SalesOrderItem"]


def test_v4_type_kinds(v4_service: Service) -> None:
    order = v4_service.entity_types["SalesOrderType"]
    status = order.property("Status")
    address = order.property("ShipToAddress")
    tags = order.property("Tags")
    assert status is not None and address is not None and tags is not None
    # 名前空間（エイリアス）は外し、種類を記録する
    assert (status.type, status.type_kind) == ("StatusType", "enum")
    assert (address.type, address.type_kind) == ("AddressType", "complex")
    # Collection(...) は外して is_collection に記録する
    assert (tags.type, tags.is_collection) == ("Edm.String", True)


# ---------------------------------------------------------------- V4: ラベル


def test_v4_label_from_external_annotations(v4_service: Service) -> None:
    order = v4_service.entity_types["SalesOrderType"]
    assert order.label == "Sales Order Header"
    assert order.property("SalesOrder").label == "Sales Order"  # type: ignore[union-attr]


def test_v4_inline_label_wins_over_external(v4_service: Service) -> None:
    customer = v4_service.entity_types["SalesOrderType"].property("Customer")
    assert customer is not None
    assert customer.label == "Sold-to Party"


def test_v4_label_with_full_namespace_and_string_element(v4_service: Service) -> None:
    qty = v4_service.entity_types["SalesOrderItemType"].property("OrderQuantity")
    assert qty is not None
    assert qty.label == "Order Quantity"


def test_v4_enum_member_label(v4_service: Service) -> None:
    status = v4_service.enum_types["StatusType"]
    assert [m.name for m in status.members] == ["Open", "Closed"]
    assert [m.value for m in status.members] == ["0", "1"]
    assert status.members[0].label == "Open"
    assert status.underlying_type == "Edm.Int32"
    assert status.is_flags is False


# ---------------------------------------------------------------- V4: ナビゲーション


def test_v4_navigation_target_and_multiplicity(v4_service: Service) -> None:
    order = v4_service.entity_types["SalesOrderType"]
    nav = order.navigation_property("_Item")
    assert nav is not None
    assert (nav.target_type, nav.multiplicity) == ("SalesOrderItemType", "*")

    back = v4_service.entity_types["SalesOrderItemType"].navigation_property("_SalesOrder")
    assert back is not None
    assert (back.target_type, back.multiplicity) == ("SalesOrderType", "1")


# ---------------------------------------------------------------- V4: EntitySet


def test_v4_entity_sets_and_shared_type(v4_service: Service) -> None:
    assert set(v4_service.entity_sets) == {"SalesOrder", "SalesOrderArchive", "SalesOrderItem"}
    assert v4_service.entity_sets_for_type("SalesOrderType") == ["SalesOrder", "SalesOrderArchive"]


def test_v4_entity_set_flags_default_true(v4_service: Service) -> None:
    flags = v4_service.entity_sets["SalesOrder"].flags
    assert flags == {"creatable": True, "updatable": True, "deletable": True}


def test_v4_entity_set_flags_from_capabilities(v4_service: Service) -> None:
    archive = v4_service.entity_sets["SalesOrderArchive"]
    assert archive.flags == {"creatable": False, "updatable": False, "deletable": False}
    assert archive.label == "Archived Sales Orders"


def test_v4_required_and_non_updatable_properties(v4_service: Service) -> None:
    so = v4_service.entity_sets["SalesOrder"]
    assert so.required_on_create == ["Customer"]
    assert so.non_updatable == ["Customer", "Status"]
    assert so.flags == {"creatable": True, "updatable": True, "deletable": True}
    assert v4_service.entity_sets["SalesOrderArchive"].required_on_create == []


def test_v4_operation_keeps_namespace_and_binding_shape(v4_service: Service) -> None:
    (approve,) = v4_service.operations["Approve"]
    assert approve.namespace == "com.example.sales"
    assert approve.binding_is_collection is False


def test_v4_property_flags_from_core_computed(v4_service: Service) -> None:
    amount = v4_service.entity_types["SalesOrderType"].property("TotalNetAmount")
    assert amount is not None
    assert amount.flags == {"creatable": False, "updatable": False}


# ---------------------------------------------------------------- V4: ComplexType


def test_v4_complex_type(v4_service: Service) -> None:
    address = v4_service.complex_types["AddressType"]
    assert [p.name for p in address.properties] == ["Street", "City"]


# ---------------------------------------------------------------- V4: 操作


def test_v4_function_overloads_are_all_kept(v4_service: Service) -> None:
    variants = v4_service.operations["GetPrice"]
    assert len(variants) == 2
    assert [[p.name for p in v.parameters] for v in variants] == [["Material"], ["Material", "Customer"]]
    assert all(v.kind == "function" and v.http_method == "GET" for v in variants)
    assert variants[0].return_type == "Edm.Decimal"


def test_v4_bound_action(v4_service: Service) -> None:
    (approve,) = v4_service.operations["Approve"]
    assert approve.kind == "action"
    assert approve.http_method == "POST"
    assert approve.is_bound is True
    assert approve.binding_type == "SalesOrderType"
    # binding parameter は parameters に含めない
    assert [p.name for p in approve.parameters] == ["Comment"]
    assert approve.return_type == "SalesOrderType"


# ---------------------------------------------------------------- V4: 異常系


def test_v4_duplicate_type_name_keeps_first(caplog: pytest.LogCaptureFixture) -> None:
    xml = """<edmx:Edmx xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx" Version="4.0">
      <edmx:DataServices>
        <Schema xmlns="http://docs.oasis-open.org/odata/ns/edm" Namespace="A">
          <EntityType Name="T"><Key><PropertyRef Name="X"/></Key><Property Name="X" Type="Edm.String"/></EntityType>
        </Schema>
        <Schema xmlns="http://docs.oasis-open.org/odata/ns/edm" Namespace="B">
          <EntityType Name="T"><Key><PropertyRef Name="Y"/></Key><Property Name="Y" Type="Edm.String"/></EntityType>
        </Schema>
      </edmx:DataServices>
    </edmx:Edmx>"""
    svc = parse_edmx_string(xml, "dup")
    assert svc.entity_types["T"].keys == ["X"]
    assert "T" in caplog.text


def test_v4_deep_path_annotations_do_not_leak_to_entity_set() -> None:
    """実ファイル（CE_SALESORDER_0001）で見つかった不具合の再発防止。

    "Container/Item/_Config" 宛ての注釈（遷移先の可否）や、NavigationRestrictions の
    入れ子 Record の値が、Item 自身の可否として貼られてはいけない。
    """
    xml = """<edmx:Edmx xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx" Version="4.01">
      <edmx:DataServices>
        <Schema xmlns="http://docs.oasis-open.org/odata/ns/edm" Namespace="S" Alias="SAP__self">
          <EntityType Name="ItemType"><Key><PropertyRef Name="X"/></Key>
            <Property Name="X" Type="Edm.String"/>
            <Property Name="Addr" Type="SAP__self.AddrType"/>
          </EntityType>
          <ComplexType Name="AddrType"><Property Name="City" Type="Edm.String"/></ComplexType>
          <EntityContainer Name="Container"><EntitySet Name="Item" EntityType="SAP__self.ItemType"/></EntityContainer>
          <Annotations Target="SAP__self.Container/Item">
            <Annotation Term="Org.OData.Capabilities.V1.NavigationRestrictions"><Record>
              <PropertyValue Property="RestrictedProperties"><Collection><Record>
                <PropertyValue Property="UpdateRestrictions"><Record>
                  <PropertyValue Property="Updatable" Bool="false"/>
                </Record></PropertyValue>
              </Record></Collection></PropertyValue>
            </Record></Annotation>
            <Annotation Term="Org.OData.Capabilities.V1.UpdateRestrictions"><Record>
              <PropertyValue Property="NonUpdatableProperties"><Collection/></PropertyValue>
            </Record></Annotation>
          </Annotations>
          <Annotations Target="SAP__self.Container/Item/_Config">
            <Annotation Term="Org.OData.Capabilities.V1.DeleteRestrictions"><Record>
              <PropertyValue Property="Deletable" Bool="false"/>
            </Record></Annotation>
          </Annotations>
          <Annotations Target="SAP__self.ItemType/Addr/City">
            <Annotation Term="com.sap.vocabularies.Common.v1.Label" String="City"/>
          </Annotations>
        </Schema>
      </edmx:DataServices>
    </edmx:Edmx>"""
    svc = parse_edmx_string(xml, "deep")
    assert svc.entity_sets["Item"].flags == {"creatable": True, "updatable": True, "deletable": True}
    assert svc.entity_types["ItemType"].property("Addr").label is None


def test_broken_xml_raises_parse_error() -> None:
    with pytest.raises(EdmxParseError):
        parse_edmx_string("<edmx:Edmx Version='4.0'><unclosed>", "broken")


def test_non_edmx_document_raises_parse_error() -> None:
    with pytest.raises(EdmxParseError):
        parse_edmx_string("<html><body>Login required</body></html>", "html")


# ---------------------------------------------------------------- V2（Phase 3）


def test_v2_service_basics(v2_service: Service) -> None:
    assert v2_service.odata_version == "2.0"
    assert v2_service.namespaces == ["API_BUSINESS_PARTNER"]
    assert set(v2_service.entity_sets) == {"A_BusinessPartner", "A_BusinessPartnerAddress"}


def test_v2_keys_properties_and_sap_label(v2_service: Service) -> None:
    bp = v2_service.entity_types["A_BusinessPartnerType"]
    assert bp.label == "Business Partner"
    assert bp.keys == ["BusinessPartner"]
    key = bp.property("BusinessPartner")
    assert key is not None
    assert (key.type, key.nullable, key.max_length, key.label) == ("Edm.String", False, 10, "Business Partner")


def test_v2_property_flags_from_sap_attributes(v2_service: Service) -> None:
    bp = v2_service.entity_types["A_BusinessPartnerType"]
    assert bp.property("BusinessPartnerFullName").flags == {"creatable": False, "updatable": False}  # type: ignore[union-attr]
    assert bp.property("CreationDate").flags == {"filterable": False}  # type: ignore[union-attr]
    assert bp.property("BusinessPartner").flags == {}  # type: ignore[union-attr]


def test_v2_navigation_resolved_through_association(v2_service: Service) -> None:
    nav = v2_service.entity_types["A_BusinessPartnerType"].navigation_property("to_BusinessPartnerAddress")
    assert nav is not None
    assert (nav.target_type, nav.multiplicity) == ("A_BusinessPartnerAddressType", "*")
    back = v2_service.entity_types["A_BusinessPartnerAddressType"].navigation_property("to_BusinessPartner")
    assert back is not None
    assert (back.target_type, back.multiplicity) == ("A_BusinessPartnerType", "1")


def test_v2_entity_set_flags_from_sap_attributes(v2_service: Service) -> None:
    assert v2_service.entity_sets["A_BusinessPartner"].flags == {"creatable": True, "updatable": True, "deletable": True}
    address = v2_service.entity_sets["A_BusinessPartnerAddress"]
    assert address.flags == {"creatable": False, "updatable": True, "deletable": False}
    assert address.label == "Addresses"


def test_v2_function_import(v2_service: Service) -> None:
    (op,) = v2_service.operations["ReleaseBusinessPartner"]
    assert (op.kind, op.http_method, op.is_bound) == ("function_import", "POST", False)
    assert [p.name for p in op.parameters] == ["BusinessPartner"]
    assert op.parameters[0].label == "Business Partner"
    assert op.return_type == "FunctionResult"


def test_v2_complex_type(v2_service: Service) -> None:
    assert [p.name for p in v2_service.complex_types["FunctionResult"].properties] == ["Success"]
